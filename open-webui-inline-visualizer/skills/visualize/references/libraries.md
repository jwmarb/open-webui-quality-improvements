# Libraries

Every URL here is allowlisted by the tool's default security level. `<script src>` first, then your code.
Wrap mounts in a retry loop: the CDN can be slower than the first tick.

```js
function mount() {
  if (!window.LIB) return setTimeout(mount, 60);
  // ... build
}
mount();
```

## Chart.js 4.5.1

```html
<div style="position:relative;width:100%;height:300px"><canvas id="c"></canvas></div>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.5.1/dist/chart.umd.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.Chart) return setTimeout(mount, 60);
    var c = IV.colors();
    Chart.defaults.color = c.textSecondary;
    Chart.defaults.borderColor = c.grid;
    Chart.defaults.font.family = getComputedStyle(document.documentElement).getPropertyValue('--font-sans');
    new Chart(document.getElementById('c'), {
      type: 'line',
      data: { labels: ['Q1','Q2','Q3','Q4'],
              datasets: [{ label: 'Revenue', data: [12,18,24,31], borderColor: c.ramp.purple,
                           backgroundColor: c.ramp.purpleFill, fill: true, tension: .35 }] },
      options: { responsive: true, maintainAspectRatio: false,
                 plugins: { legend: { display: false } },
                 scales: { y: { beginAtZero: true, grid: { color: c.grid } },
                           x: { grid: { display: false } } } }
    });
  }
  mount();
})();
</script>
```

- `maintainAspectRatio:false` **and** a sized wrapper, or the chart is 0 px tall.
- Custom HTML legends beat the built-in one for dashboards: set `legend.display:false`, draw a `.row` of
  color swatches above the canvas.
- Date axes need the adapter: `chartjs-adapter-date-fns@3.0.0/dist/chartjs-adapter-date-fns.bundle.min.js`.
- Annotations: `chartjs-plugin-annotation@3.1.0/dist/chartjs-plugin-annotation.min.js` (register it).

## ECharts 6.1.0

```html
<div id="e" style="width:100%;height:340px"></div>
<script src="https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.echarts) return setTimeout(mount, 60);
    var el = document.getElementById('e');
    var chart = echarts.init(el);
    var c = IV.colors();
    chart.setOption({
      textStyle: { color: c.textSecondary, fontFamily: 'var(--font-sans)' },
      tooltip: { trigger: 'axis' },
      legend: { bottom: 0 },
      grid: { left: 44, right: 16, top: 24, bottom: 44 },
      xAxis: { type: 'category', data: ['A','B','C','D'] },
      yAxis: { type: 'value', splitLine: { lineStyle: { color: c.grid } } },
      series: [{ type: 'bar', data: [12,18,9,22], itemStyle: { color: c.ramp.teal, borderRadius: [4,4,0,0] } }]
    });
    new ResizeObserver(function () { chart.resize(); }).observe(el);
  }
  mount();
})();
</script>
```

ECharts is the right tool for heatmap, sankey, treemap, gauge, radar, candlestick, graph, themeRiver and
large series. It handles its own theming if you pass colors; it does **not** read CSS variables, so resolve
them once with `IV.colors()`.

## Plotly 4.1.2 (minified dist)

```html
<div id="p" style="width:100%;height:340px"></div>
<script src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@4.1.2/plotly.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.Plotly) return setTimeout(mount, 60);
    var c = IV.colors();
    Plotly.newPlot('p', [{ x: [1,2,3,4], y: [2,5,4,8], type: 'scatter', mode: 'lines+markers' }], {
      paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', showlegend: false,
      margin: { l: 44, r: 16, t: 24, b: 36 },
      font: { color: c.textSecondary, family: 'var(--font-sans)', size: 12 },
      xaxis: { gridcolor: c.grid }, yaxis: { gridcolor: c.grid }
    }, { responsive: true, displayModeBar: false });
  }
  mount();
})();
</script>
```

`displayModeBar:false` matters - the default toolbar looks foreign inside chat. 3D (`scatter3d`, `surface`)
works but is heavy; keep it under ~5k points.

## Vega-Lite 6 with vega-embed 7

```html
<div id="v" style="width:100%"></div>
<script src="https://cdn.jsdelivr.net/npm/vega@6.4.0/build/vega.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-lite@6.5.0/build/vega-lite.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/vega-embed@7.3.0/build/vega-embed.min.js"></script>
<script>
(function () {
  var spec = {
    data: { values: [{k:'A',v:12},{k:'B',v:18},{k:'C',v:9}] },
    mark: { type: 'bar', cornerRadiusTopLeft: 4, cornerRadiusTopRight: 4 },
    encoding: { x: { field:'k', type:'nominal', axis:{title:null} },
                y: { field:'v', type:'quantitative' } }
  };
  function mount() {
    if (!window.vegaEmbed) return setTimeout(mount, 60);
    var c = IV.colors();
    spec.config = { background: 'transparent',
      axis: { labelColor: c.textSecondary, titleColor: c.textSecondary, gridColor: c.grid },
      range: { category: [c.ramp.purple, c.ramp.teal, c.ramp.coral, c.ramp.amber] } };
    vegaEmbed('#v', spec, { actions: false, renderer: 'canvas', theme: null });
  }
  mount();
})();
</script>
```

Add `"$schema": "https://vega.github.io/schema/vega-lite/v6.json"` in `show_chart` specs for editor help;
the renderer does not fetch it.

## Mermaid 11.12 - use `show_chart`

In `show_widget`, mermaid needs the source stored safely (a JSON string inside a `<script type="application/json">`),
because entity-escaping turns `-->` into `--&gt;`. `show_chart(library="mermaid")` does it for you:

```
show_chart(title="Cache invalidation", library="mermaid", spec="graph LR
  Write --> Bump[version++]
  Bump --> Purge[(purge cache)]
  Read --> Check{version matches?}
  Check -- yes --> Hit[cache hit]
  Check -- no --> Miss[rebuild]
")
```

The source is one string with real newlines. If you are writing JSON, `\n` inside the string is a newline too.

Supported by mermaid 11: `graph`, `flowchart`, `sequenceDiagram`, `classDiagram`, `stateDiagram-v2`, `erDiagram`,
`journey`, `gantt`, `pie`, `mindmap`, `timeline`, `quadrantChart`, `xychart-beta`, `block-beta`, `sankey-beta`.

## D3 7.9 - custom SVG

```html
<div id="d"></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.d3) return setTimeout(mount, 60);
    var c = IV.colors(), w = 680, h = 260, m = { t: 16, r: 16, b: 36, l: 44 };
    var svg = d3.select('#d').append('svg')
      .attr('viewBox', '0 0 ' + w + ' ' + h).attr('style', 'width:100%;height:auto');
    var x = d3.scaleBand().domain(['A','B','C','D']).range([m.l, w - m.r]).padding(.3);
    var y = d3.scaleLinear().domain([0, 25]).range([h - m.b, m.t]);
    svg.append('g').selectAll('rect').data([12,18,9,22]).join('rect')
      .attr('x', function (_, i) { return x(['A','B','C','D'][i]); })
      .attr('y', function (d) { return y(d); })
      .attr('width', x.bandwidth()).attr('height', function (d) { return y(0) - y(d); })
      .attr('rx', 4).attr('fill', c.ramp.teal);
  }
  mount();
})();
</script>
```

`d3.forceSimulation` continuous layouts must be stopped (`setTimeout(function(){sim.stop(); IV.refreshHeight();}, 1200)`)
or the height observer keeps firing.

World map without tiles:

```html
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/topojson-client@3.1.0/dist/topojson-client.min.js"></script>
<script>
fetch('https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-110m.json')
  .then(function (r) { return r.json(); })
  .then(function (w) { /* topojson.feature(w, w.objects.countries) */ });
</script>
```

## Three.js 0.186 via ESM

```html
<div id="scene" style="width:100%;height:320px;border-radius:12px;overflow:hidden"></div>
<script type="module">
  import * as THREE from 'https://esm.sh/three@0.186.1';
  import { OrbitControls } from 'https://esm.sh/three@0.186.1/examples/jsm/controls/OrbitControls.js';
  const host = document.getElementById('scene');
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(host.clientWidth, host.clientHeight);
  host.appendChild(renderer.domElement);
  // scene, camera, controls, lights, objects...
  renderer.setAnimationLoop(() => renderer.render(scene, camera));
</script>
```

Use it for spatial concepts, not for data charts. Cap pixel ratio at 2, and set the renderer size from the
container, then update it in a `ResizeObserver`.

## KaTeX 0.19

```html
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.19.0/dist/katex.min.css">
<div id="f" style="text-align:center;font-size:1.3rem"></div>
<script src="https://cdn.jsdelivr.net/npm/katex@0.19.0/dist/katex.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.katex) return setTimeout(mount, 60);
    katex.render('E = mc^2', document.getElementById('f'), { throwOnError: false, displayMode: true });
  }
  mount();
})();
</script>
```

Inside a JavaScript string the backslash must be doubled: `'\\frac{a}{b}'`. In the fragment's HTML the string is
already raw, so write `\\\\frac` only when the source is itself JSON-encoded.

## vis-network 10.1 (graph/network)

```html
<div id="n" style="width:100%;height:340px"></div>
<script src="https://cdn.jsdelivr.net/npm/vis-network@10.1.2/standalone/umd/vis-network.min.js"></script>
<script>
(function () {
  function mount() {
    if (!window.vis) return setTimeout(mount, 60);
    var c = IV.colors();
    new vis.Network(document.getElementById('n'), {
      nodes: new vis.DataSet([{ id: 1, label: 'API' }, { id: 2, label: 'DB' }]),
      edges: new vis.DataSet([{ from: 1, to: 2, arrows: 'to' }])
    }, { physics: { stabilization: { iterations: 150 } },
         nodes: { shape: 'box', color: { background: c.ramp.blueFill, border: c.ramp.blue },
                  font: { color: c.text, face: 'var(--font-sans)' } },
         edges: { color: c.grid, smooth: true } });
  }
  mount();
})();
</script>
```

## Not available / caveats

- **Leaflet with tile servers**: tiles come from `*.tile.openstreetmap.org`, which the default level blocks.
  Draw a GeoJSON/TopoJSON map with D3 instead, or ask the admin for the `balanced`/`open` level.
- **D3 with `d3.json` from another API**: blocked. Inline the data or use the pinned data files.
- **Anything from `unpkg.com`/`esm.sh`**: allowed, but prefer jsdelivr for a consistent cache.
- **`localStorage`, cookies, `alert`, `confirm`, `prompt`**: unavailable in the sandbox. Use the bridges.
