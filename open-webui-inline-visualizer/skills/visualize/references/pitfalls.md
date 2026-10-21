# Pitfalls

Each row is a failure seen in the wild, with the exact fix. Read this before a second attempt.

## Rendering

| Symptom | Cause | Fix |
| --- | --- | --- |
| "cannot read properties of undefined (reading 'Chart')" | library script not loaded yet | `<script src>` tag above your code, plus `if (!window.Chart) return setTimeout(mount, 60)` |
| Chart is a 0 px tall strip | canvas has no sized ancestor, or `maintainAspectRatio` defaults to true | wrapper `style="position:relative;width:100%;height:300px"` + `maintainAspectRatio:false` |
| Chart draws once then is blank after a resize | library instance not resized | ECharts: `new ResizeObserver(() => chart.resize())`; Plotly: `responsive:true`; Chart.js: `responsive:true` |
| Two charts overlap | same element id used twice | unique ids per element; `id="c1"`, `id="c2"` |
| A `<script>` in the fragment never runs | you inserted it via innerHTML somewhere, or it is inside `<template>` | keep scripts as direct children of the fragment |
| Mermaid: "No diagram type detected" | source JSON/HTML-escaped, so `-->` became `--&gt;`, or the source is a JSON string literal | use `show_chart(library="mermaid")`, or store the source in `<script type="application/json">` and `JSON.parse` it |
| Mermaid renders but is tiny | no width style | the container is `width:100%`; mermaid's svg is `max-width` by default |
| SVG clipped on the right | element beyond `viewBox` width | widen the viewBox or move the element left; never rely on overflow |
| Everything is black | `fill`/`stroke` unset on `<path>` (SVG defaults to black fill) | add `fill="none"` on connector paths, or use `.arr` |
| Arrows have no heads | `.arr` used outside an `<svg>` that has the marker defs, or a custom path with no `marker-end` | use `.arr`; the wrapper injects `#iv-arrow` into every document |
| Body of a tall page scrolls inside the chat | a fixed height larger than content | drop the fixed height; let the wrapper measure |
| Content cut off after expanding `<details>` | height not re-measured | `IV.refreshHeight()` in the toggle handler |
| Blank in dark mode only | hard-coded `#fff` / `#000` | tokens (`var(--color-text-primary)`) or `IV.colors()` |

## Security policy

| Symptom | Cause | Fix |
| --- | --- | --- |
| "Could not load https://…" | host not in the allowlist | use `cdn.jsdelivr.net`, `cdnjs.cloudflare.com`, `unpkg.com`, `esm.sh` |
| `fetch()` rejects | `connect-src` is limited to those CDNs | inline the data, or fetch a pinned atlas JSON from jsdelivr |
| Images do not appear | remote images blocked at `strict` | inline SVG, data URI, or ask the admin for `balanced` |
| Map tiles blank | tile servers are remote images | draw GeoJSON with D3 |
| Form submit does nothing | `form-action 'none'` | use buttons and JS instead of `<form action>` |
| `localStorage` throws SecurityError | opaque origin | `saveState` / `loadState`, or an in-memory object |
| `alert`, `confirm`, `prompt` do nothing | they are no-ops in a sandboxed iframe | `toast`, inline status text, or a modal built in the fragment |
| `window.open` blocked | popup blocked without user activation | call it from a click handler; `openLink` falls back to a message |

## Data and chart correctness

| Symptom | Cause | Fix |
| --- | --- | --- |
| Axis starts at a non-zero value on bars | Chart.js default for some datasets | `beginAtZero:true` |
| Labels overlap on the x axis | too many categories at chat width | rotate, drop to every nth label, or switch to horizontal bars |
| Numbers are unreadable (`0.4213721`) | raw data passed through | format before handing it to the chart |
| Legend repeats every series in a single-series chart | default legend | `plugins.legend.display:false` |
| Same color for every series | palette not applied | omit `backgroundColor`/`color` and let the wrapper assign ramps (they clear 3:1 on the card), or pass `IV.colors().ramp.*` |
| Bars are pale and wash out | Chart.js's own default is a translucent blue | omit the colors (the wrapper substitutes ramp strokes) or set `backgroundColor` to a `.stroke` value, never an `rgba(..., .2)` |
| Tooltip/tick text says nothing (`v => ...` ignored) | a JSON spec cannot carry a function | `show_chart` compiles string `callback`/`formatter` values, but prefer passing formatted data over a callback |
| Two y-axes with no labels | dual axes used for unrelated units | label both, or split into two charts |
| Pie with 12 slices | wrong chart | bar chart, sorted |

## Tool behaviour

| Symptom | Cause | Fix |
| --- | --- | --- |
| `show_widget` returns `status: error, stage: preflight` | the widget threw before rendering; the message names the error | fix and call again (twice maximum); do not repeat the same fragment |
| `show_widget` returns `status: error, stage: spec` | `show_chart` spec is not valid JSON | double-quote keys and strings, remove comments and trailing commas |
| `show_widget` returns `status: error` "widget_code is empty" | you called it with an empty string, or only a document wrapper | pass a real fragment |
| `widget_code` or `spec` is refused as too large | over 200 kB of HTML, or 1 MB of JSON | aggregate the data, drop the inline dataset, or split into two visuals |
| No visual appears but the call succeeded | Open WebUI was called through a client that ignores embeds (rare) | the text answer must still stand alone |
| The visual appears twice | you called the tool twice for the same visual | one tool call per visual |
| White border around the visual | you set a background on `body` or `html` | keep the page transparent; use `.card` for a surface |

## Layout

| Symptom | Cause | Fix |
| --- | --- | --- |
| Horizontal scrollbar at narrow widths | fixed pixel widths | `width:100%`, `max-width`, `.grid` |
| Two columns squeeze into 12 px | too many columns for 360 px | `.grid` with `minmax(160px,1fr)` wraps on its own |
| Text touches the card edge | missing padding | `.card` already pads; a custom div needs `padding:1rem` |
| Buttons look unstyled | a class spelling typo, or a `style` attribute overriding everything | use `class="primary"` only for the accent action |
| Everything is 700-weight and loud | hard-coded `font-weight:600/700` | weights are 400 and 500 only |
| Gradients/shadows look wrong | they read as noise on a chat surface | remove them |
| Long label overflows the SVG box | fixed box width | measure with `getComputedTextLength()` and grow the rect, or wrap into two lines |

## Process

| Symptom | Fix |
| --- | --- |
| You are about to paste HTML into the message | Don't. The tool renders it; the message describes it. |
| You want to show three visuals in one turn | One visual, then prose, then another only if the user needs both. |
| The user asked a yes/no question | Answer in prose. No visual. |
| The visual is decorative | Remove it. Every element must carry information. |
| You are on your third failed attempt | Stop. Show a short text answer, mention the visual failed, and offer to retry. |
