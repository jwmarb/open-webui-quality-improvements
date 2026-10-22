"""Pure tests for the Blackhole panel HTML renderers (Task 13).

The renderers are the XSS boundary for model output inside the sandboxed embed
iframe: every piece of ledger/config text must be escaped, and every document
must be self-contained (inline style, no external resources, no scripts).
"""

from __future__ import annotations

from open_webui_blackhole.config import default_config, parse_config
from open_webui_blackhole.om.agents.observer import ObservationDraft
from open_webui_blackhole.om.agents.reflector import ReflectionDraft
from open_webui_blackhole.om.projection import LedgerProjection
from open_webui_blackhole.render_html import (
    render_export_html,
    render_memory_html,
    render_notice_html,
    render_settings_html,
)

#: Content that would break out of markup if left unescaped.
XSS = '<script>alert(1)</script>"><img onerror=alert(2)></pre>'


def _observation(content: str = "obs content") -> ObservationDraft:
    return ObservationDraft(
        id="a1b2c3d4e5f6",
        content=content,
        relevance="high",
        source_entry_ids=("#1",),
        timestamp="2026-01-02 03:04",
        token_count=4,
    )


def _reflection(content: str = "ref content") -> ReflectionDraft:
    return ReflectionDraft(
        id="f6e5d4c3b2a1",
        content=content,
        supporting_observation_ids=("a1b2c3d4e5f6",),
        token_count=4,
    )


def test_documents_are_self_contained():
    docs = [
        render_notice_html("hello"),
        render_memory_html(LedgerProjection(observations=(), reflections=())),
        render_export_html("c1", LedgerProjection(observations=(), reflections=()), "md"),
        render_settings_html(default_config()),
    ]
    for doc in docs:
        assert doc.startswith("<!DOCTYPE html>")
        assert "<style>" in doc
        assert "<script" not in doc
        assert "http://" not in doc
        assert "https://" not in doc


def test_memory_escapes_model_output():
    doc = render_memory_html(LedgerProjection(
        observations=(_observation(XSS),),
        reflections=(_reflection(XSS),),
    ))
    assert "&lt;script&gt;" in doc
    assert "&quot;&gt;&lt;img onerror=alert(2)&gt;" in doc
    assert "&lt;/pre&gt;" in doc
    assert XSS not in doc
    # Ids, timestamps and relevance badges are rendered.
    assert "a1b2c3d4e5f6" in doc
    assert "f6e5d4c3b2a1" in doc
    assert "2026-01-02 03:04" in doc
    assert "high" in doc


def test_memory_empty_sections_and_counts():
    doc = render_memory_html(LedgerProjection(observations=(), reflections=()))
    assert doc.count("None yet.") == 2

    doc2 = render_memory_html(LedgerProjection(
        observations=(_observation(), _observation(), _observation()),
        reflections=(_reflection(),),
    ))
    assert "None yet." not in doc2
    assert "3 observations" in doc2
    assert "1 reflection" in doc2


def test_export_escapes_markdown_and_has_download_link():
    md = f"# Blackhole Memory Export\n\n{XSS}\n"
    doc = render_export_html("c1abcdef0123", LedgerProjection(observations=(), reflections=()), md)
    # Data-URI download link with the documented filename (chat id truncated to 8).
    assert "data:text/markdown;charset=utf-8," in doc
    assert 'download="blackhole-memory-c1abcdef.md"' in doc
    # The markdown is percent-encoded in the URI...
    assert "%3Cscript%3E" in doc
    # ...and escaped inside the <pre>.
    assert "&lt;script&gt;" in doc
    assert XSS not in doc


def test_settings_renders_flattened_keys_and_json():
    config = parse_config({
        "compaction": {"compactAfterTokens": 1234, "keepRecentMessages": 9},
        "cooldownSeconds": 300,
        "debug": True,
    })
    doc = render_settings_html(config)
    assert "compaction.compactAfterTokens" in doc
    assert "1234" in doc
    assert "compaction.keepRecentMessages" in doc
    assert "cooldownSeconds" in doc
    assert "300" in doc
    assert "true" in doc
    # The JSON block is escaped (quotes become &quot;).
    assert "&quot;" in doc


def test_settings_escapes_model_output_in_values():
    config = parse_config({"models": {"observer": [XSS]}})
    doc = render_settings_html(config)
    assert XSS not in doc
    assert "&lt;script&gt;" in doc


def test_notice_escapes():
    doc = render_notice_html(XSS)
    assert XSS not in doc
    assert "&lt;script&gt;" in doc
