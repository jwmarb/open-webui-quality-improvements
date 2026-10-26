"""open_webui_blackhole — core package for the Open WebUI blackhole port.

Deterministic conversation compaction and session-aware observational memory,
shipped as a small, host-neutral, dependency-free (stdlib + httpx) package that
the four thin Open WebUI plugin shims import.
"""

from .config import (
    BlackholeConfig,
    CompactionConfig,
    MemoryConfig,
    ModelsConfig,
    config_to_dict,
    config_to_json,
    default_config,
    parse_config,
)

__all__ = [
    "BlackholeConfig",
    "CompactionConfig",
    "MemoryConfig",
    "ModelsConfig",
    "config_to_dict",
    "config_to_json",
    "default_config",
    "parse_config",
    "__version__",
]

__version__ = "0.1.1"
