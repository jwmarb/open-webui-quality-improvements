"""Shared constants for the offline test suites."""

from __future__ import annotations

#: Logical plugin id -> source file at the repository root (plugins/ was flattened).
PLUGIN_FILENAMES = {"blackhole_filter": "filter.py", "blackhole_recall": "tool.py",
                    "blackhole_action": "action.py", "blackhole_event": "event.py"}
