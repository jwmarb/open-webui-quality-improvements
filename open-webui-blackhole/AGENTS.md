# open-webui-blackhole — Context manager for Open WebUI: four plugins (filter / tool / action / event) plus an embedded core package that compacts long chats and keeps an observational memory.

## OVERVIEW
Blackhole keeps long conversations inside the model's context window using deterministic compaction and session-aware observational memory. Four Open WebUI plugins — the `blackhole_filter` function, the `blackhole_recall` tool, and the `blackhole_action` + `blackhole_event` functions — each embed the core package `open_webui_blackhole` at install time, so they run on a stock Open WebUI image with no `pip install` on the server. Host contract pinned to 0.12.3.

## WHERE TO LOOK
| Want to know | Where |
| --- | --- |
| All settings (Valves) + compaction trigger + memory scheduling | filter.py:105 (`class Filter`; `Valves` :108, `valves_to_config` :67, `inlet` :241, `outlet` :305) |
| `blackhole_recall` tool (BM25+regex recall, `#N` / `#N:path` / `#N:text`) | tool.py:60 (`class Tools`) |
| Per-message buttons (Compact now, Memory view, Export, Settings) | action.py:38 (`class Action`) |
| Lifecycle events (ledger tables, cleanup, orphan sweep) | event.py:50 (`class Event`); whitelist event.py:28-39 |
| Installer (embeds core, uploads plugins) | install.py:628 (`main`); bundler `build_bundle` :366 / `bundle_plugin` :395 |
| Import hook spliced into each plugin (hand-maintained template) | bootstrap.py |
| Core package (compaction, ledger, memory workers) | open_webui_blackhole/open_webui_blackhole/ — see its AGENTS.md |
| Packaging (dev extras, mypy strict) | open_webui_blackhole/pyproject.toml |
| Offline + live test suites | tests/ — see its AGENTS.md |
| Install routes, flags, acceptance checklist, uninstall | INSTALL.md |

## CONVENTIONS
- Every plugin declares `required_open_webui_version: 0.12.3` (tool.py:5, filter.py:5, action.py:5, event.py:5).
- Settings live ONLY in the Filter's Valves. Only the Action reads the copy the Filter saves (`action.py:132`), so it sees settings only after the Filter has run once. The Tool reads no config.
- Plugin module shape: a `title:` / `author:` / `version:` / `required_open_webui_version:` / `description:` docstring, then `from __future__ import annotations` as the first statement, then a `try/except Exception: _CORE = False` guard around the core import, so the plugin still loads (as a no-op) when the core is missing. The bundler anchors on that literal `__future__` line and hard-fails without it (install.py:344, :397).
- Never add `toggle` to `Filter`. In 0.12.3 only filters that define `toggle` are gated, so leaving it out is what makes the global filter run everywhere (filter.py:194-196).
- Injectable test seams must be underscore-prefixed, so that `get_functions_from_tool` does not publish them as tools (tool.py:66-69).
- Keep background-task strong references in the core's `BACKGROUND_TASKS`, not in a module-level set, because Open WebUI re-execs a changed plugin into a fresh module (filter.py:48-52).
- Each plugin's `description:` is duplicated in `install.py:57-74` (`*_DESCRIPTION`). Change both.
- Ledger storage lives in Open WebUI's own database (tables `blackhole_ledger_entry`, `blackhole_state`, `blackhole_config`) — it survives restarts and image upgrades.
- No plugin manifest: Open WebUI discovers plugins by file name; `install.py` is the only CLI entry point.

## COMMANDS
- `bash run_tests.sh` (mode 644 — invoke with `bash`) — offline: compileall (plugins, install.py, tests) + pytest + mypy on core and plugins; auto-selects `~/.conda/envs/owui/bin/python` when present (it is not on this machine), so set `PYTHON=` explicitly
- `cd open_webui_blackhole && pip install -e ".[dev]"` — dev extras: pytest, mypy, pydantic==2.13.4, regex==2026.5.9, sqlalchemy (open_webui_blackhole/pyproject.toml:14-21); requires-python >=3.11. **REQUIRED**: without the editable install the suite cannot collect at all (18 `ModuleNotFoundError: open_webui_blackhole.*`)
- `python -m pytest` (quiet — addopts `-q` per pyproject.toml:27-28)
- `cd open_webui_blackhole && python -m mypy open_webui_blackhole` and `python -m mypy --config-file pyproject.toml ../filter.py ../tool.py ../action.py ../event.py` (strict, python_version 3.11)
- Export bundled plugins without uploading: `python install.py --export-dir bundled/` (INSTALL.md:72)
- Optional custom image: `docker build -t open-webui-blackhole:0.12.3 .` (Dockerfile; pip-installs the core into `ghcr.io/open-webui/open-webui:v0.12.3`)
- Real-instance smoke: `python tests/live_smoke.py --base-url URL --token JWT --model MODEL` (README.md:104)

## ANTI-PATTERNS
- Do not paste the plain repo plugin files into the Admin Panel as-is — they carry no core. Export the bundled copies first (INSTALL.md:69-72).
- Do not edit the embedded core in the Admin Panel's code editor — edit `open_webui_blackhole/` and re-run `install.py` (README.md:93).
- Do not turn on Open WebUI's built-in context compaction while Blackhole is on — the two compactors conflict (README.md:88).
- Mixed bundles resolve by newest core version, so a stale plugin logs `keeping core bundle …; re-run install.py`. Re-run the full installer to align them (INSTALL.md:33). Bundle order follows the core `__version__` only; the pyproject `version = "0.1.0"` is decorative.
- bootstrap.py says "generated … do not edit" (bootstrap.py:1), but it is the hand-maintained hook template that install.py:369 reads verbatim. It cannot run standalone, because it references `_BLACKHOLE_BUNDLE*` names that exist only after splicing.
- Token counts are estimates (`characters / 4`), so CJK-heavy chats can run over budget (README.md:90). Use one server process per database: memory runs de-duplicate within a process, not across servers sharing one DB (README.md:91).
- docs/superpowers/ (spec + plan, 2026-10-17) predate the `worker_disable_reasoning` valve (filter.py:185-190).
