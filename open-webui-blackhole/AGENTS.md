# open-webui-blackhole — Context manager for Open WebUI: four plugins (filter / tool / action / event) plus an embedded core package that compacts long chats and keeps an observational memory.

## OVERVIEW
Blackhole keeps long conversations inside the model's context window using deterministic compaction and session-aware observational memory. Four Open WebUI plugins — the `blackhole_filter` function, the `blackhole_recall` tool, and the `blackhole_action` + `blackhole_event` functions — each embed the core package `open_webui_blackhole` at install time, so they run on a stock Open WebUI image with no `pip install` on the server. Host contract requires >= 0.12.3, verified on 0.12.3 and 0.13.3.

## WHERE TO LOOK
| Want to know | Where |
| --- | --- |
| All settings (Valves) + compaction trigger + memory scheduling | filter.py:105 (`class Filter`; `Valves` :108, `valves_to_config` :67, `inlet` :241, `outlet` :305) |
| `blackhole_recall` tool (BM25+regex recall, `#N` / `#N:path` / `#N:text`) | tool.py:60 (`class Tools`; `blackhole_recall` :84) |
| Per-message buttons (Compact now, Memory view, Export, Settings) | action.py:38 (`class Action`) |
| Lifecycle events (ledger tables, cleanup, orphan sweep) | event.py:50 (`class Event`); whitelist event.py:28-39; tables are also bootstrapped at module import (event.py:159-167) |
| Installer (embeds core, uploads plugins) | install.py:655 (`main`), `parse_args` :550; bundler `build_bundle` :370 / `bundle_plugin` :399 / `same_content` :387; tool sharing `upsert_tool` :435 |
| Default config as JSON (mirrors the Filter Valves defaults) | config.example.json |
| Import hook spliced into each plugin (hand-maintained template) | bootstrap.py |
| Core package (compaction, ledger, memory workers) | open_webui_blackhole/open_webui_blackhole/ — see its AGENTS.md |
| Packaging (dev extras, mypy strict) | open_webui_blackhole/pyproject.toml |
| Offline + live test suites | tests/ — see its AGENTS.md |
| Install routes, flags, acceptance checklist, uninstall | INSTALL.md |

## CONVENTIONS
- Every plugin declares `required_open_webui_version: 0.12.3` (tool.py:5, filter.py:5, action.py:5, event.py:5) — the minimum; the installer is verified on 0.12.3 and 0.13.3.
- Settings live ONLY in the Filter's Valves. Only the Action reads the copy the Filter saves (`action.py:132`), so it sees settings only after the Filter has run once. The Tool reads no config.
- Plugin module shape: a `title:` / `author:` / `version:` / `required_open_webui_version:` / `description:` docstring, then `from __future__ import annotations` as the first statement, then a `try/except Exception: _CORE = False` guard around the core import, so the plugin still loads (as a no-op) when the core is missing. The bundler anchors on that literal `__future__` line (`FUTURE_IMPORT`, install.py:348) and hard-fails without it (:402).
- Never add `toggle` to `Filter`. In 0.12.3 only filters that define `toggle` are gated, so leaving it out is what makes the global filter run everywhere (filter.py:194-196).
- Injectable test seams must be underscore-prefixed, so that `get_functions_from_tool` does not publish them as tools (tool.py:65-67, event.py:64-65).
- Keep background-task strong references in the core's `BACKGROUND_TASKS`, not in a module-level set, because Open WebUI re-execs a changed plugin into a fresh module (filter.py:48-52).
- Each plugin's `description:` is duplicated in `install.py:61-75` (`*_DESCRIPTION`). Change both — they have already drifted (event.py:6 carries a parenthetical `EVENT_DESCRIPTION` lacks).
- Bundle = three lines (`_BLACKHOLE_BUNDLE_DIGEST` sha256 over core sources **and** the hook, `_BLACKHOLE_BUNDLE_VERSION` tuple from core `__version__`, `_BLACKHOLE_BUNDLE` b85+zlib blob) plus the hook, spliced right after the `__future__` line. `same_content` (install.py:387) ignores the blob line because zlib-ng output differs across machines — the digest is the identity, so a `bootstrap.py`-only edit still replaces the live core.
- Tools get `access_grants` (`PUBLIC_GRANT`, install.py:309); functions do not — 0.12.3 functions have none (install.py:489-490). Since 0.13.3's update endpoints ignore `access_grants`, the installer sends sharing to `/api/v1/tools/id/{id}/access/update` (that route exists in 0.12.3 too) and re-enables a tool an admin had switched off via `/toggle` — tools gained `is_active` in 0.13.3 (functions were already toggled this way). `/access/update` replaces every grant, so `grants_to_send` (:416) merges the existing rows in (via `_plain_grants` :411, which keeps only the three grant keys), and a refused toggle is reported, not fatal: that route needs ownership or `BYPASS_ADMIN_ACCESS_CONTROL` where `/update` accepts a plain admin.
- Ledger storage lives in Open WebUI's own database (tables `blackhole_ledger_entry`, `blackhole_state`, `blackhole_config`) — it survives restarts and image upgrades.
- No plugin manifest: Open WebUI discovers plugins by file name; `install.py` is the only CLI entry point.

## COMMANDS
- `bash run_tests.sh` — compileall (plugins, install.py, tests — not bootstrap.py or the core) + pytest + two mypy runs; takes no flags (a `--live` is silently ignored), and keeps going after a failing step, exiting non-zero at the end
- `cd open_webui_blackhole && pip install -e ".[dev]"` — dev extras: pytest, mypy, pydantic==2.13.4, regex==2026.5.9, sqlalchemy (open_webui_blackhole/pyproject.toml:14-21); requires-python >=3.11. **REQUIRED**: without the editable install the suite cannot collect at all (18 `ModuleNotFoundError: open_webui_blackhole.*`)
- `python -m pytest` (quiet — addopts `-q` per pyproject.toml:27-28)
- `cd open_webui_blackhole && python -m mypy open_webui_blackhole` and `python -m mypy --config-file pyproject.toml ../filter.py ../tool.py ../action.py ../event.py` (strict, python_version 3.11)
- Export bundled plugins without uploading: `python install.py --export-dir bundled/` (INSTALL.md:72). Other local flags: `--no-bundle` (needs the custom image), `--functions-only` / `--tool-only`, `--source-dir`, `--id-prefix` (install.py:572-589)
- Optional custom image, only for `--no-bundle` installs: `docker build -t open-webui-blackhole:0.12.3 .` (Dockerfile:8; pip-installs the core into `ghcr.io/open-webui/open-webui:v0.12.3`; an embedded bundle still takes precedence)
- Real-instance smoke: `python tests/live_smoke.py --base-url URL --token JWT --model MODEL` (README.md:104); its compaction check is deterministic — a compaction-on turn's provider-reported `prompt_tokens` is compared against a compaction-off turn's, with a model-quote fallback only when the provider sends no usage.

## ANTI-PATTERNS
- Do not paste the plain repo plugin files into the Admin Panel as-is — they carry no core. Export the bundled copies first (INSTALL.md:69-72).
- Do not edit the embedded core in the Admin Panel's code editor — edit `open_webui_blackhole/` and re-run `install.py` (README.md:93).
- Do not turn on Open WebUI's built-in context compaction while Blackhole is on — the two compactors conflict (README.md:88).
- Mixed bundles resolve by newest core version, so a stale plugin logs `keeping core bundle …; re-run install.py`. Re-run the full installer to align them (INSTALL.md:33). Bundle order follows the core `__version__` only; the pyproject `version = "0.1.0"` is decorative.
- bootstrap.py says "generated … do not edit" (bootstrap.py:1), but it is the hand-maintained hook template that `build_bundle` reads verbatim (install.py:373). It cannot run standalone, because it references `_BLACKHOLE_BUNDLE*` names that exist only after splicing.
- Token counts are estimates (`characters / 4`), so CJK-heavy chats can run over budget (README.md:90). Use one server process per database: memory runs de-duplicate within a process, not across servers sharing one DB (README.md:91).
- `--id-prefix` does not prefix the core's DB tables, so a side-by-side test install shares the real ledger and gives users a second set of buttons (install.py:578-582). `--uninstall` leaves the tables in place.
- docs/superpowers/ (spec + plan, 2026-10-17) predate the `worker_disable_reasoning` valve (filter.py:184-191).
