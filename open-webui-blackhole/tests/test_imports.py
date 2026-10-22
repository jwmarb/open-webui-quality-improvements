"""Packaging and import hygiene (Task 14)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ("blackhole_filter", "blackhole_recall", "blackhole_action", "blackhole_event")
#: Logical plugin id -> source file at the repository root (plugins/ was flattened).
PLUGIN_FILENAMES = {"blackhole_filter": "filter.py", "blackhole_recall": "tool.py",
                    "blackhole_action": "action.py", "blackhole_event": "event.py"}


def test_core_imports_without_open_webui(tmp_path):
    """The core package must import with no Open WebUI on the path.

    It runs in a fresh interpreter whose working directory is outside the
    repo. From the repo root, ``open_webui_blackhole/`` (the project folder)
    would shadow the installed package as an empty namespace package.
    """
    import subprocess

    code = (
        "import sys; sys.modules['open_webui'] = None\n"
        "import importlib, open_webui_blackhole as b\n"
        "assert b.__version__ == '0.1.0', b.__version__\n"
        "for sub in ('config', 'ledger', 'search', 'host', 'render_html', 'compile', 'om.runtime',\n"
        "            'om.model_call', 'om.projection', 'om.records'):\n"
        "    importlib.import_module('open_webui_blackhole.' + sub)\n"
        "assert sys.modules['open_webui'] is None\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize("name", PLUGINS)
def test_each_plugin_file_defines_one_host_class_and_frontmatter(name):
    path = ROOT / PLUGIN_FILENAMES[name]
    source = path.read_text(encoding="utf-8")
    assert source.startswith('"""\ntitle: ')
    assert "required_open_webui_version: 0.12.3" in source.split('"""')[1]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    host_classes = [c for c in ("Pipe", "Filter", "Tools", "Action", "Event") if hasattr(module, c)]
    expected = {"blackhole_filter": "Filter", "blackhole_recall": "Tools",
                "blackhole_action": "Action", "blackhole_event": "Event"}[name]
    # Open WebUI's loader picks the first of Pipe/Filter/Action/Event it finds.
    assert host_classes == [expected]
    getattr(module, expected)()  # constructs with no arguments, as the loader does


def test_config_example_round_trips_to_defaults():
    from open_webui_blackhole.config import config_to_dict, default_config, parse_config

    data = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    assert parse_config(data) == default_config()
    assert data == config_to_dict(default_config())


def test_filter_valves_defaults_match_config_example():
    from open_webui_blackhole.config import parse_config

    spec = importlib.util.spec_from_file_location("blackhole_filter", ROOT / "filter.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    assert module.valves_to_config(module.Filter.Valves()) == parse_config(data)


def test_dockerfile_pins_the_verified_host_version():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM ghcr.io/open-webui/open-webui:v0.12.3" in dockerfile
    assert "pip install" in dockerfile and "open_webui_blackhole" in dockerfile
