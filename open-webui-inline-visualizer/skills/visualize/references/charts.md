# Charts

## Choose the chart

| Question | Chart | `show_chart` library |
| --- | --- | --- |
| Compare categories | bar (horizontal if names are long) | `chartjs` / `vega-lite` |
| Change over time | line, area for cumulative | `chartjs` / `vega-lite` |
| Part of a whole, ≤5 parts | doughnut or 100% stacked bar | `chartjs` |
| Distribution | histogram, box plot, violin | `echarts` |
| Relationship between two numbers | scatter with a trend line | `chartjs` / `plotly` |
| Two dimensions over a grid | heatmap | `echarts` |
| Flow between stages | sankey | `echarts` |
| Hierarchy | treemap, sunburst | `echarts` |
| Many series, ranked | small multiples of bars | `chartjs` with several canvases |
| Progress toward a target | gauge or bullet bar | `echarts` |
| Scientific / 3D surface | surface, 3D scatter | `plotly` |
| Table → chart with no design decisions | bar/line from fields | `vega-lite` |

Never: a pie chart with 12 slices, a 3D pie, dual axes that hide the relationship, or a line chart over
unordered categories.

## `show_chart` in practice

`spec` is always a **string**. For JSON libraries it must be valid JSON (double quotes, no trailing commas, no
JavaScript expressions). For mermaid it is raw mermaid source.

### Chart.js - bar with a highlight

```
show_chart(title="Latency by service", library="chartjs", height=300, spec='{
  "type": "bar",
  "data": {
    "labels": ["Gateway", "Auth", "Catalog", "Cart", "Search"],
    "datasets": [{
      "label": "p95 (ms)",
      "data": [182, 96, 141, 128, 310],
      "backgroundColor": ["#0F6E56", "#0F6E56", "#0F6E56", "#0F6E56", "#A32D2D"],
      "borderRadius": 4
    }]
  },
  "options": {
    "indexAxis": "y",
    "plugins": { "legend": { "display": false } },
    "scales": { "x": { "beginAtZero": true, "title": { "display": true, "text": "milliseconds" } } }
  }
}')
```

The tool applies theme colors to text, grid, legend and tooltip. Set `backgroundColor` per bar only when the
color *means* something (one red bar among neutral ones). Otherwise omit it and let the palette apply.

### Chart.js - time series with two series

```
show_chart(title="Requests and errors", library="chartjs", height=320, spec='{
  "type": "line",
  "data": {
    "labels": ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"],
    "datasets": [
      { "label": "Requests (k)", "data": [820, 932, 901, 934, 1290, 1330, 1320], "tension": 0.35 },
      { "label": "Errors (k)", "data": [12, 15, 11, 19, 34, 28, 26], "tension": 0.35, "yAxisID": "y2" }
    ]
  },
  "options": {
    "interaction": { "mode": "index", "intersect": false },
    "scales": {
      "y":  { "beginAtZero": true, "position": "left" },
      "y2": { "beginAtZero": true, "position": "right", "grid": { "drawOnChartArea": false } }
    }
  }
}')
```

Two axes are acceptable only when the units genuinely differ (volume vs. count) and both axes are labelled.

### ECharts - heatmap

```
show_chart(title="Load by hour and weekday", library="echarts", height=320, spec='{
  "tooltip": { "position": "top" },
  "grid": { "height": "62%", "top": "12%" },
  "xAxis": { "type": "category", "data": ["Mon","Tue","Wed","Thu","Fri"] },
  "yAxis": { "type": "category", "data": ["00","06","12","18"] },
  "visualMap": { "min": 0, "max": 10, "calculable": true, "orient": "horizontal", "left": "center", "bottom": 0 },
  "series": [{ "type": "heatmap", "data": [[0,0,2],[0,1,5],[1,0,7],[1,1,3],[2,0,4],[2,1,8],
                                          [3,0,6],[3,1,2],[4,0,9],[4,1,4]] }]
}')
```

### ECharts - sankey

```
show_chart(title="Request path volume", library="echarts", height=340, spec='{
  "series": [{
    "type": "sankey",
    "data": [{ "name": "Ingest" }, { "name": "Parse" }, { "name": "Model" },
             { "name": "Cache" }, { "name": "Response" }],
    "links": [
      { "source": "Ingest", "target": "Parse", "value": 80 },
      { "source": "Parse", "target": "Model", "value": 68 },
      { "source": "Parse", "target": "Cache", "value": 12 },
      { "source": "Model", "target": "Response", "value": 58 },
      { "source": "Model", "target": "Cache", "value": 10 }
    ]
  }]
}')
```

### Vega-Lite - the fastest route from a table

```
show_chart(title="Score by model", library="vega-lite", height=300, spec='{
  "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
  "data": { "values": [
    { "model": "A", "score": 78 }, { "model": "B", "score": 91 },
    { "model": "C", "score": 64 }, { "model": "D", "score": 88 }
  ]},
  "mark": { "type": "bar", "cornerRadiusTopLeft": 4, "cornerRadiusTopRight": 4 },
  "encoding": {
    "x": { "field": "model", "type": "nominal", "axis": { "title": null } },
    "y": { "field": "score", "type": "quantitative", "axis": { "title": "Score" } },
    "color": { "field": "score", "type": "quantitative", "legend": null }
  }
}')
```

Vega-Lite is declarative: if you find yourself computing scales, you wanted ECharts or D3.

### Plotly - surface or 3D scatter

```
show_chart(title="Cost surface", library="plotly", height=360, spec='{
  "data": [{ "z": [[1,2,3],[4,5,6],[7,8,9]], "type": "surface", "colorscale": "Viridis" }],
  "layout": { "margin": { "l": 0, "r": 0, "t": 10, "b": 0 } }
}')
```

## Dashboards

A dashboard is a grid of small, self-contained readings, not a wall of charts. Rules:

1. **Numbers first.** 2–4 `.metric` cards with a caption and a delta. One idea per card.
2. **One chart carries the story.** The rest are supporting: a table, a small breakdown, a status list.
3. **Three tiers at most**: headline numbers → one chart → detail table or `<details>`.
4. **No more than 3 colors** with meaning. Gray for everything neutral.

```html
<div class="grid" style="margin-bottom:12px">
  <div class="card"><div class="metric-label">Requests</div><div class="metric">1.24M</div>
    <div class="muted" style="font-size:.8rem">+8.2% week over week</div></div>
  <div class="card"><div class="metric-label">p95 latency</div><div class="metric">182<span style="font-size:1rem"> ms</span></div>
    <div class="muted" style="font-size:.8rem">−11 ms</div></div>
  <div class="card"><div class="metric-label">Error rate</div><div class="metric">0.42<span style="font-size:1rem">%</span></div>
    <div class="badge ok">within SLO</div></div>
</div>
<div class="card">
  <div class="row between" style="margin-bottom:8px"><strong style="font-weight:500">Throughput by region</strong>
    <span class="badge info">live</span></div>
  <table>
    <thead><tr><th>Region</th><th>RPS</th><th align="right">p50</th><th align="right">p99</th></tr></thead>
    <tbody>
      <tr><td>us-east</td><td>4,120</td><td align="right">42 ms</td><td align="right">210 ms</td></tr>
      <tr><td>eu-west</td><td>2,980</td><td align="right">51 ms</td><td align="right">244 ms</td></tr>
    </tbody>
  </table>
  <details><summary>How this was measured</summary>
    <p class="muted">Rolling five-minute window, client timings, TLS included.</p></details>
</div>
```

## Numbers and labels

- Format at the data boundary, not in the chart config: `$1.24M`, `-4.5%`, `182 ms`, `1,240`.
- Right-align numeric columns (`align="right"` or `class="num"`) and use tabular figures (automatic for `.num`).
- Axis titles carry units. "Latency" is ambiguous; "Latency (ms, p95)" is not.
- Round to 2–3 significant digits. `0.42137` in a `0.42` story is noise.
- Label the interesting point directly on the chart when there is exactly one.

## Data honesty

- Bar charts start at zero. Lines may not, but say so if the axis is cropped.
- Do not interpolate beyond the data range; a dashed extrapolation is a claim.
- Show the sample size when it is small (`n=8`) and say so in the prose, not in a tooltip.
- If the data is illustrative, label it: "illustrative" in the caption or a `.badge`.
