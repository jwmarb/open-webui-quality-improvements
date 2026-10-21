"""Fixtures: what a model is expected to write, rendered by the test harness.

Each entry is either a fragment (`body`) or a declarative chart
(`library` + `spec`). They double as executable examples for the skill.
"""

BODIES = {
    "svg-flow": """
<style>
  .flow-title { font-size: 15px; font-weight: 500; margin: 0 0 10px; }
</style>
<div class="flow-title">Request lifecycle</div>
<svg viewBox="0 0 660 150" role="img" aria-label="Request lifecycle flow">
  <g class="c-blue node" onclick="sendPrompt('Explain the client step in more detail')">
    <rect class="box" x="10" y="45" width="130" height="52" rx="10"/>
    <text class="th" x="75" y="76" text-anchor="middle" dominant-baseline="central">Client</text>
  </g>
  <path class="arr" d="M142 71 H206"/>
  <g class="c-teal node">
    <rect class="box" x="208" y="45" width="130" height="52" rx="10"/>
    <text class="th" x="273" y="76" text-anchor="middle" dominant-baseline="central">Gateway</text>
  </g>
  <path class="arr" d="M340 71 H404"/>
  <g class="c-amber node">
    <rect class="box" x="406" y="45" width="130" height="52" rx="10"/>
    <text class="th" x="471" y="76" text-anchor="middle" dominant-baseline="central">Model</text>
  </g>
  <text class="ts" x="75" y="118" text-anchor="middle">retries 2x</text>
  <text class="ts" x="471" y="118" text-anchor="middle">streams tokens</text>
</svg>
""",
    "html-dashboard": """
<div class="grid" style="margin-bottom:12px">
  <div class="card"><div class="metric-label">Requests</div><div class="metric">1.24M</div><div class="muted" style="font-size:.8rem">+8.2% wk</div></div>
  <div class="card"><div class="metric-label">p95 latency</div><div class="metric">182<span style="font-size:1rem"> ms</span></div><div class="muted" style="font-size:.8rem">−11 ms</div></div>
  <div class="card"><div class="metric-label">Error rate</div><div class="metric">0.42<span style="font-size:1rem">%</span></div><div class="badge ok">within SLO</div></div>
</div>
<div class="card">
  <div class="row between" style="margin-bottom:8px">
    <strong style="font-weight:500">Throughput by region</strong>
    <span class="badge info">live</span>
  </div>
  <table>
    <thead><tr><th>Region</th><th>RPS</th><th align="right">p50</th><th align="right">p99</th></tr></thead>
    <tbody>
      <tr><td>us-east</td><td>4,120</td><td align="right">42 ms</td><td align="right">210 ms</td></tr>
      <tr><td>eu-west</td><td>2,980</td><td align="right">51 ms</td><td align="right">244 ms</td></tr>
      <tr><td>ap-south</td><td>1,240</td><td align="right">68 ms</td><td align="right">301 ms</td></tr>
    </tbody>
  </table>
  <details><summary>How these were measured</summary>
    <p class="muted">Rolling 5-minute window, client-side timings, TLS included.</p>
  </details>
</div>
""",
    "html-interactive": """
<div class="card">
  <label for="rate">Interest rate: <strong id="rateOut">6%</strong></label>
  <input id="rate" type="range" min="1" max="12" step="0.5" value="6">
  <div class="row" style="margin-top:10px">
    <button class="primary" onclick="saveState('rate', document.getElementById('rate').value); toast('Saved')">Save</button>
    <button onclick="copyText(document.getElementById('rateOut').textContent)">Copy</button>
    <button onclick="sendPrompt('Explain compounding at ' + document.getElementById('rateOut').textContent)">Ask about this</button>
  </div>
  <p class="muted" id="out" style="margin:10px 0 0"></p>
</div>
<script>
  var rate = document.getElementById('rate');
  var saved = loadState('rate', null);
  if (saved !== null) rate.value = saved;
  function render() {
    var r = Number(rate.value) / 100;
    document.getElementById('rateOut').textContent = rate.value + '%';
    document.getElementById('out').textContent = '$10,000 after 10 years: $' +
      Math.round(10000 * Math.pow(1 + r, 10)).toLocaleString();
  }
  rate.addEventListener('input', render);
  render();
</script>
""",
    "math-katex": """
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.19.0/dist/katex.min.css">
<div class="card" style="text-align:center;padding:1.4rem">
  <div id="formula" style="font-size:1.35rem"></div>
  <p class="muted" style="margin-top:.8rem">Compound interest, solved for time.</p>
</div>
<script src="https://cdn.jsdelivr.net/npm/katex@0.19.0/dist/katex.min.js"></script>
<script>
  function mount() {
    if (!window.katex) return setTimeout(mount, 50);
    katex.render("t = \\\\frac{\\\\ln(A/P)}{n\\\\,\\\\ln(1 + r/n)}", document.getElementById('formula'), {throwOnError: false});
  }
  mount();
</script>
""",
    "d3-worldmap": """
<div id="map" style="width:100%"></div>
<p class="ts" style="color:var(--color-text-secondary);font-size:.8rem">Population share, illustrative shading.</p>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/topojson-client@3.1.0/dist/topojson-client.min.js"></script>
<script>
  function mount() {
    if (!window.d3 || !window.topojson) return setTimeout(mount, 60);
    var w = Math.min(document.body.clientWidth || 640, 760), h = Math.round(w * 0.5);
    var svg = d3.select('#map').append('svg').attr('viewBox', '0 0 ' + w + ' ' + h);
    var c = IV.colors();
    var proj = d3.geoNaturalEarth1().fitSize([w, h], {type: 'Sphere'});
    var path = d3.geoPath(proj);
    svg.append('path').datum({type: 'Sphere'}).attr('d', path)
      .attr('fill', 'none').attr('stroke', c.grid);
    var color = d3.scaleSequential(d3.interpolateViridis).domain([0, 8.5]);
    fetch('https://cdn.jsdelivr.net/npm/world-atlas@2.0.2/countries-110m.json')
      .then(function (r) { return r.json(); })
      .then(function (world) {
        var countries = topojson.feature(world, world.objects.countries).features;
        svg.append('g').selectAll('path').data(countries).join('path')
          .attr('d', path)
          .attr('fill', function (d, i) { return color((i * 37 % 85) / 10); })
          .attr('stroke', c.surface).attr('stroke-width', 0.4)
          .append('title').text(function (d) { return d.properties.name; });
        IV.refreshHeight();
      })
      .catch(function (e) { IV.reportError(e, 'worldmap'); });
  }
  mount();
</script>
""",
    "d3-force": """
<div id="graph"></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script>
  function mount() {
    if (!window.d3) return setTimeout(mount, 60);
    var w = 640, h = 280, c = IV.colors();
    var nodes = ['ingest', 'buffer', 'encode', 'index', 'serve', 'cache'].map(function (id) { return {id: id}; });
    var links = [{source: 'ingest', target: 'buffer'}, {source: 'buffer', target: 'encode'},
      {source: 'encode', target: 'index'}, {source: 'index', target: 'serve'},
      {source: 'serve', target: 'cache'}, {source: 'cache', target: 'serve'}];
    var svg = d3.select('#graph').append('svg').attr('viewBox', '0 0 ' + w + ' ' + h).attr('width', '100%');
    var sim = d3.forceSimulation(nodes)
      .force('link', d3.forceLink(links).id(function (d) { return d.id; }).distance(90))
      .force('charge', d3.forceManyBody().strength(-220))
      .force('center', d3.forceCenter(w / 2, h / 2));
    var link = svg.append('g').selectAll('line').data(links).join('line')
      .attr('stroke', c.grid).attr('stroke-width', 1.4);
    var node = svg.append('g').selectAll('g').data(nodes).join('g');
    node.append('circle').attr('r', 22).attr('fill', c.ramp.blueFill).attr('stroke', c.ramp.blue);
    node.append('text').text(function (d) { return d.id; })
      .attr('text-anchor', 'middle').attr('dy', '0.35em').attr('font-size', 10).attr('fill', c.text);
    sim.on('tick', function () {
      link.attr('x1', function (d) { return d.source.x; }).attr('y1', function (d) { return d.source.y; })
        .attr('x2', function (d) { return d.target.x; }).attr('y2', function (d) { return d.target.y; });
      node.attr('transform', function (d) { return 'translate(' + d.x + ',' + d.y + ')'; });
    });
    setTimeout(function () { sim.stop(); IV.refreshHeight(); }, 1200);
  }
  mount();
</script>
""",
    "three-orbits": """
<div id="scene" style="width:100%;height:300px;border-radius:12px;overflow:hidden"></div>
<p class="muted" style="font-size:.8rem;margin-top:.4rem">Drag to orbit. Illustrative, not to scale.</p>
<script type="module">
  const run = async () => {
    const THREE = await import('https://esm.sh/three@0.186.1');
    const { OrbitControls } = await import('https://esm.sh/three@0.186.1/examples/jsm/controls/OrbitControls.js');
    const host = document.getElementById('scene');
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.setSize(host.clientWidth, 300);
    host.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(45, host.clientWidth / 300, 0.1, 100);
    camera.position.set(0, 2.2, 6.2);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.autoRotate = true;
    const sun = new THREE.Mesh(new THREE.SphereGeometry(0.9, 32, 32),
      new THREE.MeshBasicMaterial({ color: 0xF0B429 }));
    scene.add(sun);
    const planets = [[1.9, 0.18, 0x5DCAA5], [2.7, 0.24, 0x85B7EB], [3.6, 0.2, 0xF0997B]];
    planets.forEach(([r, size, color]) => {
      const orbit = new THREE.Mesh(new THREE.RingGeometry(r - 0.004, r + 0.004, 96),
        new THREE.MeshBasicMaterial({ color: 0x8A94A6, transparent: true, opacity: 0.35, side: THREE.DoubleSide }));
      orbit.rotation.x = Math.PI / 2; scene.add(orbit);
      const p = new THREE.Mesh(new THREE.SphereGeometry(size, 24, 24),
        new THREE.MeshStandardMaterial({ color, roughness: 0.6 }));
      p.userData.r = r; scene.add(p);
    });
    scene.add(new THREE.AmbientLight(0xffffff, 0.9));
    const clock = new THREE.Clock();
    renderer.setAnimationLoop(() => {
      const t = clock.getElapsedTime();
      scene.children.filter(o => o.userData.r).forEach((p, i) => {
        const a = t * (0.5 - i * 0.11) + i * 2;
        p.position.set(Math.cos(a) * p.userData.r, 0, Math.sin(a) * p.userData.r);
      });
      controls.update();
      renderer.render(scene, camera);
    });
    new ResizeObserver(() => {
      renderer.setSize(host.clientWidth, 300);
      camera.aspect = host.clientWidth / 300;
      camera.updateProjectionMatrix();
    }).observe(host);
  };
  run().catch((e) => IV.reportError(e, 'three'));
</script>
""",
    "broken-script": """
<div class="card"><p>This widget throws on purpose.</p></div>
<script>
  document.getElementById('nope').textContent = 'boom';
</script>
""",
}

CHARTS = {
    # No colours named: the wrapper must supply the ramps (contrast regression).
    "chartjs-uncolored": ("chartjs", {
        "type": "bar",
        "data": {"labels": ["Gateway", "Auth", "Search"],
                 "datasets": [{"label": "p95 latency (ms)", "data": [182, 96, 310]}]},
        "options": {"scales": {"y": {"beginAtZero": True, "title": {"display": True, "text": "ms"},
                                     "ticks": {"callback": "v => v + ' ms'"}}}},
    }),
    "chartjs-doughnut": ("chartjs", {
        "type": "doughnut",
        "data": {"labels": ["Free", "Pro", "Team"], "datasets": [{"data": [64, 28, 8]}]},
    }),
    "chartjs-line": ("chartjs", {
        "type": "line",
        "data": {
            "labels": ["2019", "2020", "2021", "2022", "2023", "2024"],
            "datasets": [
                {"label": "Revenue", "data": [12, 15, 19, 24, 31, 39], "borderColor": "#534AB7",
                 "backgroundColor": "rgba(83,74,183,.14)", "fill": True, "tension": 0.35},
                {"label": "Cost", "data": [9, 11, 14, 17, 21, 26], "borderColor": "#0F6E56", "tension": 0.35},
            ],
        },
        "options": {"plugins": {"legend": {"position": "bottom"}}},
    }),
    "chartjs-bar-stacked": ("chartjs", {
        "type": "bar",
        "data": {
            "labels": ["Q1", "Q2", "Q3", "Q4"],
            "datasets": [
                {"label": "New", "data": [18, 24, 21, 30]},
                {"label": "Returning", "data": [32, 36, 41, 44]},
            ],
        },
        "options": {"scales": {"x": {"stacked": True}, "y": {"stacked": True}}},
    }),
    "echarts-heatmap": ("echarts", {
        "tooltip": {"position": "top"},
        "grid": {"height": "62%", "top": "12%"},
        "xAxis": {"type": "category", "data": ["Mon", "Tue", "Wed", "Thu", "Fri"]},
        "yAxis": {"type": "category", "data": ["00", "06", "12", "18"]},
        "visualMap": {"min": 0, "max": 10, "calculable": True, "orient": "horizontal", "left": "center", "bottom": 0},
        "series": [{"name": "Load", "type": "heatmap", "data": [[0, 0, 2], [0, 1, 5], [1, 0, 7], [1, 1, 3],
                                                                [2, 0, 4], [2, 1, 8], [3, 0, 6], [3, 1, 2],
                                                                [4, 0, 9], [4, 1, 4]]}],
    }),
    "echarts-sankey": ("echarts", {
        "series": [{"type": "sankey", "data": [{"name": "Input"}, {"name": "Parse"}, {"name": "Model"},
                                              {"name": "Cache"}, {"name": "Output"}],
                    "links": [{"source": "Input", "target": "Parse", "value": 80},
                              {"source": "Parse", "target": "Model", "value": 70},
                              {"source": "Parse", "target": "Cache", "value": 10},
                              {"source": "Model", "target": "Output", "value": 60},
                              {"source": "Model", "target": "Cache", "value": 10}]}],
    }),
    "plotly-scatter": ("plotly", {
        "data": [{"x": [1, 2, 3, 4, 5, 6, 7], "y": [2, 4, 3, 7, 6, 9, 11], "type": "scatter",
                  "mode": "lines+markers", "name": "Throughput"}],
        "layout": {"title": {"text": "Weekly throughput"}, "showlegend": False},
    }),
    "plotly-3d": ("plotly", {
        "data": [{"z": [[1, 2, 3], [4, 5, 6], [7, 8, 9]], "type": "surface", "colorscale": "Viridis"}],
        "layout": {"margin": {"l": 0, "r": 0, "t": 10, "b": 0}},
    }),
    "vega-bar": ("vega-lite", {
        "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
        "data": {"values": [
            {"model": "A", "score": 78}, {"model": "B", "score": 91}, {"model": "C", "score": 64},
            {"model": "D", "score": 88},
        ]},
        "mark": {"type": "bar", "cornerRadiusTopLeft": 4, "cornerRadiusTopRight": 4},
        "encoding": {
            "x": {"field": "model", "type": "nominal", "axis": {"title": None}},
            "y": {"field": "score", "type": "quantitative", "axis": {"title": "Score"}},
            "color": {"field": "score", "type": "quantitative", "legend": None},
        },
    }),
    "vega-line": ("vega-lite", {
        "data": {"values": [{"m": "Jan", "v": 12}, {"m": "Feb", "v": 18}, {"m": "Mar", "v": 15},
                            {"m": "Apr", "v": 24}, {"m": "May", "v": 29}]},
        "mark": {"type": "line", "point": True},
        "encoding": {"x": {"field": "m", "type": "ordinal"}, "y": {"field": "v", "type": "quantitative"}},
    }),
    "mermaid-flow": ("mermaid", """graph LR
  A[User asks] --> B{Visual helps?}
  B -- yes --> C[show_widget]
  B -- no --> D[Text answer]
  C --> E[Browser preflight]
  E -- error --> F[Model fixes it]
  E -- ok --> G[Rendered inline]
  F --> C
"""),
    "mermaid-sequence": ("mermaid", """sequenceDiagram
  participant U as User
  participant M as Model
  participant T as Tool
  participant B as Browser
  U->>M: "show me the latency breakdown"
  M->>T: show_widget(title, code)
  T->>B: preflight render
  B-->>T: ok
  T-->>M: rendered
  M-->>U: "The tail is in the gateway..."
"""),
}
