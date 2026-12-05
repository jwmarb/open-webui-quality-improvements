# Diagrams

An SVG diagram fails in a narrow set of ways: text wider than its box, arrows that stop inside a shape,
overlapping labels, or a viewBox that clips the right edge. Plan the geometry before you draw.

## Plan in a coordinate system

1. Pick a viewBox that matches the rendered width: `0 0 680 H` reads well in the chat column.
2. Lay out on a **grid**: 12 px between sibling items, 24 px between tiers, 16 px page margin.
3. Reserve space for labels **before** placing boxes. A subtitle under a box needs 16–18 px.
4. Draw back-to-front: connectors first, then boxes, then text. Connectors behind boxes never look broken.

## Text metrics (13–14 px system font)

| Content | Approximate width |
| --- | --- |
| lowercase letter | 7 px |
| uppercase letter / digit | 8 px |
| space | 4 px |
| 20 characters (mixed) | ~140 px |

Box width = label width + 2 × 12 px padding, minimum 80 px. If a label must fit a fixed box, break it into
two `<text>` lines (second line `dy="16"`) rather than shrinking the font below 11 px.

The reliable way is to measure after insert:

```html
<script>
  document.querySelectorAll('svg text[data-fit]').forEach(function (t) {
    var rect = t.parentNode.querySelector('rect');
    if (!rect) return;
    var need = t.getComputedTextLength() + 24;
    var have = Number(rect.getAttribute('width'));
    if (need > have) {
      rect.setAttribute('width', need);
      t.setAttribute('x', Number(rect.getAttribute('x')) + need / 2);
    }
  });
  IV.refreshHeight();
</script>
```

## Arrows

- `.arr` already sets a marker, `fill:none` and a stroke that follows the group's ramp.
- Start and end the line **6–8 px outside** the box edge. Ending at the edge puts the arrowhead under the stroke.
- Straight connectors: `M x1 y y H x2`. Vertical: `M x y1 V y2`. Elbows: `M x1 y1 H xm V y2 H x2` with
  `rx` rounded by a short arc (`M x1 y1 H xm-8 Q xm y1 xm y1+8 V y2`).
- Two boxes side by side, arrow between them: `M (x1+w1+6) cy H (x2-8)`.
- Label a connector with `<text class="ts">` **above** the line, centered on its midpoint, 6 px up.
- Never route two arrows through the same corridor. Offset parallel runs by 8 px.

## Boxes

```html
<svg viewBox="0 0 680 150" role="img" aria-label="Request lifecycle">
  <g class="c-blue node" onclick="sendPrompt('Explain the client step')">
    <rect class="box" x="10" y="45" width="130" height="52" rx="10"/>
    <text class="th" x="75" y="76" text-anchor="middle" dominant-baseline="central">Client</text>
  </g>
  <path class="arr" d="M142 71 H206"/>
  <g class="c-teal node">
    <rect class="box" x="208" y="45" width="130" height="52" rx="10"/>
    <text class="th" x="273" y="76" text-anchor="middle" dominant-baseline="central">Gateway</text>
  </g>
</svg>
```

- `rx="8"` (small) / `10–12` (standard). Circles for participants, rounded rectangles for steps, diamonds for
  decisions (`<path d="M cx cy-30 L cx+44 cy L cx cy+30 L cx-44 cy Z" class="box"/>`), cylinders/parallelograms
  for stored data.
- Text: `text-anchor="middle"` + `dominant-baseline="central"` when centered; left-align long labels at `x+12`.
- A group is clickable when the whole `<g>` carries `class="node"` and `onclick`; give it `role="button"` and
  `tabindex="0"` only if it is the primary interaction.

## Three diagram shapes

**Structural** (what it is made of): tiers of equal-size boxes, connectors only between adjacent tiers.
Maximum 4 boxes per tier; a fifth means you have two diagrams.

**Flow** (what happens in order): one direction, decisions branch downward, the failure path is visually
distinct (`c-red`), and the happy path stays neutral.

**Illustrative** (how it feels): fewer boxes, more whitespace, one label per element, an annotation with a
leader line. Use this for teaching a concept, not for documenting a system.

## Annotated timeline

```html
<svg viewBox="0 0 680 120" role="img" aria-label="Timeline">
  <line x1="24" y1="70" x2="656" y2="70" stroke="var(--color-border-secondary)" stroke-width="1.5"/>
  <g class="c-amber"><circle cx="120" cy="70" r="6" fill="var(--c-stroke)"/></g>
  <text class="th" x="120" y="46" text-anchor="middle">2021</text>
  <text class="ts" x="120" y="94" text-anchor="middle">first release</text>
  <g class="c-teal"><circle cx="420" cy="70" r="6" fill="var(--c-stroke)"/></g>
  <text class="th" x="420" y="46" text-anchor="middle">2024</text>
  <text class="ts" x="420" y="94" text-anchor="middle">rewrite</text>
</svg>
```

Alternate label sides when two events are closer than ~90 px.

## Comparison layout

Two cards side by side beat one table for two options; a table beats cards for four or more.

```html
<div class="grid">
  <div class="card"><div class="row between"><strong style="font-weight:500">Option A</strong>
    <span class="badge ok">recommended</span></div>
    <ul style="margin:.6rem 0 0"><li>Cheaper at rest</li><li>Warm starts</li></ul></div>
  <div class="card"><div class="row between"><strong style="font-weight:500">Option B</strong></div>
    <ul style="margin:.6rem 0 0"><li>Simpler ops</li><li>Cold-start penalty</li></ul></div>
</div>
```

## Legends and labels

- A legend is for ≥3 categories. With two, label the marks directly.
- Color is never the only channel: add a shape, a dash, or a text label.
- Every diagram gets a caption or a title in the prose. Do not repeat the title inside the SVG.

## Self-check for diagrams

- [ ] Every box is at least 24 px wider than its longest line of text.
- [ ] No arrowhead touches a box outline; every arrow has 6–8 px of air at both ends.
- [ ] Labels do not overlap other labels or lines.
- [ ] The rightmost element ends at least 12 px before `viewBox` width.
- [ ] `role="img"` and `aria-label` on the `<svg>`, describing what it shows.
- [ ] Reads in both themes (no hard-coded fills on text).
