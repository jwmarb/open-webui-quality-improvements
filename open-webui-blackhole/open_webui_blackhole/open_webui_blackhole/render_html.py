"""Self-contained HTML panels for the Blackhole action plugin (Task 13).

Pure stdlib (``html`` + ``urllib.parse`` only). Every renderer returns ONE
complete HTML document: inline ``<style>``, no external resources, no scripts.
Light/dark adaptation via ``prefers-color-scheme``.

Ledger and config text originates from model output, so every piece of it is
passed through ``html.escape(..., quote=True)`` — this is an XSS boundary even
inside the sandboxed embed iframe (scripts run, same-origin does not).
"""

from __future__ import annotations

import html
import json
import urllib.parse

from open_webui_blackhole.config import BlackholeConfig, config_to_dict
from open_webui_blackhole.om.projection import LedgerProjection

__all__ = [
    "render_export_html",
    "render_memory_html",
    "render_notice_html",
    "render_settings_html",
]

#: Shared, self-contained styling. No external resources, no scripts.
_STYLE = """
:root {
  color-scheme: light dark;
  --bg: #ffffff; --fg: #1c1c1e; --muted: #6b6b70;
  --card: #f4f4f5; --border: #d9d9de; --badge: #e8e8ec;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #1c1c1e; --fg: #ececf1; --muted: #9a9aa2;
    --card: #2a2a2e; --border: #3a3a40; --badge: #3a3a40;
  }
}
body { margin: 0; padding: 14px; background: var(--bg); color: var(--fg);
       font: 14px/1.5 system-ui, -apple-system, sans-serif; }
h1 { font-size: 16px; margin: 0 0 4px; }
h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .05em;
     color: var(--muted); margin: 16px 0 6px; }
p { margin: 4px 0; }
.muted { color: var(--muted); }
ul { list-style: none; margin: 0; padding: 0; }
li { background: var(--card); border: 1px solid var(--border); border-radius: 6px;
     padding: 8px 10px; margin: 6px 0; }
.id { font-family: ui-monospace, monospace; font-size: 11px; color: var(--muted); }
.badge { display: inline-block; background: var(--badge); border-radius: 4px;
         padding: 1px 6px; font-size: 11px; }
pre { background: var(--card); border: 1px solid var(--border); border-radius: 6px;
      padding: 10px; overflow: auto; font-size: 12px; white-space: pre-wrap;
      word-break: break-word; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; border-bottom: 1px solid var(--border);
         padding: 4px 8px; font-size: 13px; }
th { color: var(--muted); font-weight: 600; }
td.key { font-family: ui-monospace, monospace; font-size: 12px; color: var(--muted); }
a.download { display: inline-block; background: var(--card);
             border: 1px solid var(--border); border-radius: 6px;
             padding: 6px 12px; margin: 8px 0; text-decoration: none;
             color: var(--fg); font-size: 13px; }
"""


def _document(title: str, body: str) -> str:
    """Wrap ``body`` in a self-contained HTML document."""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title, quote=True)}</title>"
        f"<style>{_STYLE}</style>"
        f"</head><body>{body}</body></html>"
    )


def render_notice_html(text: str) -> str:
    """A minimal panel carrying a single informational message."""
    return _document("Blackhole", f'<p>{html.escape(text, quote=True)}</p>')


def render_memory_html(projection: LedgerProjection) -> str:
    """The memory panel: reflections then observations, chronological.

    Each observation shows its 12-hex id, timestamp, relevance badge and
    content. Empty sections say "None yet." and the header gives the counts.
    """
    reflections = projection.reflections
    observations = projection.observations

    body = [
        "<h1>Blackhole Memory</h1>",
        f'<p class="muted">{len(reflections)} reflection'
        f"{'s' if len(reflections) != 1 else ''} &middot; "
        f"{len(observations)} observation"
        f"{'s' if len(observations) != 1 else ''}</p>",
        "<h2>Reflections</h2>",
    ]
    if reflections:
        items = "".join(
            f"<li>{html.escape(r.content, quote=True)}"
            f'<span class="id">{html.escape(r.id, quote=True)}</span></li>'
            for r in reflections
        )
        body.append(f"<ul>{items}</ul>")
    else:
        body.append('<p class="muted">None yet.</p>')

    body.append("<h2>Observations</h2>")
    if observations:
        items = "".join(
            f'<li><span class="badge">{html.escape(o.relevance, quote=True)}</span> '
            f'<span class="id">{html.escape(o.id, quote=True)}</span> '
            f'<span class="muted">{html.escape(o.timestamp, quote=True)}</span><br>'
            f"{html.escape(o.content, quote=True)}</li>"
            for o in observations
        )
        body.append(f"<ul>{items}</ul>")
    else:
        body.append('<p class="muted">None yet.</p>')

    return _document("Blackhole Memory", "".join(body))


def render_export_html(chat_id: str, projection: LedgerProjection, markdown: str) -> str:
    """The export panel: the markdown in a ``<pre>`` plus a download link.

    The download uses a ``data:text/markdown;charset=utf-8,`` URI with the
    markdown percent-encoded and ``download="blackhole-memory-<chat_id[:8]>.md"``
    (sandboxed embeds allow downloads).
    """
    uri = "data:text/markdown;charset=utf-8," + urllib.parse.quote(markdown, safe="")
    filename = f"blackhole-memory-{chat_id[:8]}.md"
    body = (
        "<h1>Blackhole Memory Export</h1>"
        f'<p class="muted">{len(projection.reflections)} reflections &middot; '
        f"{len(projection.observations)} observations</p>"
        f'<a class="download" href="{uri}" '
        f'download="{html.escape(filename, quote=True)}">Download .md</a>'
        f"<pre>{html.escape(markdown, quote=True)}</pre>"
    )
    return _document("Blackhole Memory Export", body)


def _flatten(mapping: dict[str, object], prefix: str = "") -> list[tuple[str, object]]:
    """Flatten nested dicts into dotted-key rows (lists stay leaf values)."""
    rows: list[tuple[str, object]] = []
    for key, value in mapping.items():
        full = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            rows.extend(_flatten(value, full))
        else:
            rows.append((full, value))
    return rows


def _fmt_value(value: object) -> str:
    """Render a config value as display text (JSON-style booleans)."""
    if value is None:
        return "(none)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) if value else "(empty)"
    return str(value)


def render_settings_html(config: BlackholeConfig) -> str:
    """The settings panel: flattened dotted camelCase key/value table + JSON."""
    data = config_to_dict(config)
    rows = "".join(
        f'<tr><td class="key">{html.escape(key, quote=True)}</td>'
        f"<td>{html.escape(_fmt_value(value), quote=True)}</td></tr>"
        for key, value in _flatten(data)
    )

    body = (
        "<h1>Blackhole Settings</h1>"
        "<p>Stored configuration (camelCase). Edit it in Admin Panel → "
        "Functions → Blackhole filter → Valves, where the same "
        "settings use snake_case names (e.g. compactAfterTokens = "
        "compact_after_tokens).</p>"
        f"<table><tr><th>Key</th><th>Value</th></tr>{rows}</table>"
        f'<pre>{html.escape(json.dumps(data, indent=2), quote=True)}</pre>'
    )
    return _document("Blackhole Settings", body)
