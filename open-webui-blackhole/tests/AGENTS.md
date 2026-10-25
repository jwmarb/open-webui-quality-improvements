# tests — Offline pytest suite for the Blackhole plugins, core, and installer: the Open WebUI runtime, server, and model are never imported.

## OVERVIEW
Offline pytest suite covering the four plugin shims, the host adapter, ledger storage, the deterministic compaction core, the OM agents (Observer/Reflector/Dropper), recall search, config, installer, and HTML renderers. Open WebUI, FastAPI, and the model are all faked, so the suite runs with just pytest + sqlalchemy + regex (dev extras in `../open_webui_blackhole/pyproject.toml`). Layout: `plugins/`, `om/`, `compile/` subdirs mirror the source, plus root-level suites and one manual smoke script.

## WHERE TO LOOK
- Shared constants: conftest.py:1-7 — `PLUGIN_FILENAMES` (logical plugin id → root source file)
- Plugin shim tests: plugins/ (test_action_event.py, test_filter.py, test_integration.py, test_recall_tool.py)
- OM agent tests: om/ (mirrors `open_webui_blackhole/om/` — observer, reflector, dropper, model_call, records, runtime)
- Compaction core: compile/test_pipeline.py
- Root-level suites: test_config.py, test_host.py, test_imports.py, test_install.py, test_ledger_store.py, test_ledger_host_store.py, test_ledger_projection.py, test_render_html.py, test_search.py
- Real-server smoke (manual, NOT a pytest module): live_smoke.py

## CONVENTIONS
- One test file per module/agent (`test_<name>.py`), plain functions, no test classes; the module docstring names the task and the pinned behavior.
- Hand-written underscore helpers (`_load`, `_chain`, `_make_replay`) plus module-level data builders; `pytest.mark.parametrize` only where a family repeats.
- No pytest-asyncio: sync test functions call `asyncio.run(...)`.
- Plugin files are loaded by path via `importlib.util.spec_from_file_location` (plugins/test_integration.py:34) — mirroring how Open WebUI execs them — and seams (`_store_factory` / `_replay_factory` / `_adapter_factory`) are injected as lambdas.
- `open_webui.*` fakes are installed into `sys.modules` and purged via `monkeypatch` so they auto-restore (test_host.py:527).
- The installer tests run an in-process `ThreadingHTTPServer` fake OWUI (test_install.py:168).
- Offline by construction: nothing touches a real server or model; the installer's TLS case is skipped when `openssl` is absent.

## COMMANDS
- Full suite: `python -m pytest` from the blackhole root (quiet — `addopts = "-q"` per pyproject.toml)
- Single file: `python -m pytest tests/test_install.py`
- Everything (compileall + pytest + mypy): `./run_tests.sh` from the blackhole root
- Live smoke: `python tests/live_smoke.py --base-url URL --token JWT --model MODEL` (manual)

## ANTI-PATTERNS
- Do not run pytest from inside `open_webui_blackhole/` — the suite lives at the blackhole root.
- Do not import `open_webui` / `open_webui_blackhole.om` at module-import time in a mocked module — load plugin files by path and inject seams instead.
- Do not leave `sys.modules` fakes outside `monkeypatch` / fixture teardown.
- Do not add network or model calls to the suite — live coverage belongs in live_smoke.py only.
