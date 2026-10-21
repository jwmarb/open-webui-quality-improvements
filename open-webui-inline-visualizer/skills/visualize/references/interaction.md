# Interaction

A visual becomes a tool when one control changes what you see. Add interaction only where the user would
otherwise ask a follow-up question.

## Controls

```html
<div class="card">
  <div class="row between"><label for="rate">Interest rate</label>
    <strong id="rateOut">6%</strong></div>
  <input id="rate" type="range" min="1" max="12" step="0.5" value="6" aria-label="Interest rate, percent">
  <p class="muted" id="out" style="margin:.7rem 0 0"></p>
</div>
<script>
(function () {
  var rate = document.getElementById('rate');
  var saved = loadState('rate', null);
  if (saved !== null) rate.value = saved;
  function render() {
    var r = Number(rate.value) / 100;
    document.getElementById('rateOut').textContent = rate.value + '%';
    document.getElementById('out').textContent =
      '$10,000 grows to $' + Math.round(10000 * Math.pow(1 + r, 10)).toLocaleString() + ' in 10 years.';
    saveState('rate', rate.value);
  }
  rate.addEventListener('input', render);
  render();
})();
</script>
```

Rules that keep it feeling native:
- Label every control. `<label for>` for form elements, `aria-label` when the visible text is elsewhere.
- Update on `input`, not `change`, for sliders. `input` feels live; `change` waits for release.
- One control changes one thing. Two sliders plus a select is a toy, not an explainer.
- Show the value next to the label, not only on the control.
- Never auto-play audio or looping motion. Respect `prefers-reduced-motion` (the wrapper already does).

## Tabs

```html
<div class="row" role="tablist" style="margin-bottom:.6rem">
  <button role="tab" aria-selected="true" data-tab="a" class="primary">By region</button>
  <button role="tab" aria-selected="false" data-tab="b">By service</button>
</div>
<div data-panel="a">…</div>
<div data-panel="b" hidden>…</div>
<script>
  document.querySelectorAll('[role=tab]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('[role=tab]').forEach(function (b) {
        b.classList.toggle('primary', b === btn);
        b.setAttribute('aria-selected', String(b === btn));
      });
      document.querySelectorAll('[data-panel]').forEach(function (p) {
        p.hidden = p.getAttribute('data-panel') !== btn.getAttribute('data-tab');
      });
      IV.refreshHeight();
    });
  });
</script>
```

Tabs earn their place when the panels are genuinely alternative views of the same object. Otherwise show both.

## Drill-down by asking

The highest-value interaction is a click that asks the model a better question:

```html
<g class="c-red node" role="button" tabindex="0"
   onclick="sendPrompt('Why does search have a p95 of 310 ms while the others sit near 150 ms?')">
  <rect class="box" x="480" y="40" width="150" height="52" rx="10"/>
  <text class="th" x="555" y="66" text-anchor="middle" dominant-baseline="central">Search</text>
</g>
```

Write the prompt as a *question a person would ask*, naming the element and the observation. The user should
never have to retype the context. One clickable layer per visual; not every rectangle.

## Copy and export

```html
<button onclick="copyText('p95 by service: gateway 182 ms, auth 96 ms, catalog 141 ms')">Copy data</button>
```

The wrapper already offers PNG and standalone-HTML export in its hover toolbar. Do not build your own unless
the visual needs a specific format (CSV, SVG source, a prompt).

## State

`saveState(key, value)` / `loadState(key, fallback)` are scoped to the message. With Open WebUI's
"iframe Sandbox Allow Same Origin" enabled they survive reloads; otherwise they survive until the page is
reloaded. Always pass a sensible fallback and never assume a saved value exists.

Use it for: slider positions, selected tab, expanded rows, a sorted column. Not for data.

## Async work

```js
fetch('https://cdn.jsdelivr.net/npm/us-atlas@3.0.1/states-10m.json')
  .then(function (r) { return r.json(); })
  .then(render)
  .catch(function (e) { IV.reportError(e, 'states'); });
```

Only allowlisted hosts answer. Anything else fails by design - catch it and show a readable message rather
than a blank area.

## Theme

Read `IV.theme()` when you build. Register `IV.onTheme(function (theme) { ... })` only to
re-apply colors when the user flips the theme - it fires on change, not on registration, so
anything it references must already exist.

```js
var chart = new Chart(el, config);
IV.onTheme(function () { chart.options.color = IV.colors().textSecondary; chart.update('none'); });
```

## Height

The wrapper re-measures on load and on resize. After a layout change that is not a size change of the document
switching panels, expanding a `<details>`, appending rows - call `IV.refreshHeight()`. Without it the frame can
be left with a stale height and the user sees a cut-off card.

## Accessibility

- Real controls, real labels, visible focus (the design system provides it).
- `role="img"` + `aria-label` on SVG; describe the meaning, not the shapes.
- Do not encode meaning in color alone; pair with text, shape, or position.
- Contrast: tokens are chosen for AA on their surface. Never place `--color-text-secondary` on a colored fill.
- Keyboard: anything clickable should be reachable if it is the main path. Decorative hover is fine as-is.

## Mobile width

The chat column narrows to ~360 px. Check that:
- `.grid` cards wrap into one column (they do automatically).
- Tables either fit or are wrapped in `<div style="overflow-x:auto">`.
- SVG with `viewBox` scales; do not set `width="680"`.
- Button rows wrap (`.row` already wraps) and no button text is clipped.
