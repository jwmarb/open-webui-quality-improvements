# tests — Offline pytest suite for the Blackhole plugins, core, and installer: the Open WebUI runtime, server, and model are never imported.

## OVERVIEW
Offline pytest suite covering the four plugin shims, the host adapter, ledger storage, the deterministic compaction core, the OM agents (Observer/Reflector/Dropper), recall search, config, installer, and HTML renderers. Open WebUI, FastAPI, and the model are all faked, so the suite runs with just pytest + sqlalchemy + regex (dev extras in `../open_webui_blackhole/pyproject.toml`). Layout: `om/` and `compile/` mirror the core package. `plugins/` covers the four root plugin files (flattened, conftest.py:5). There are also root-level suites and one manual smoke script.

## WHERE TO LOOK
- Shared constants: conftest.py:1-7 — only `PLUGIN_FILENAMES` (logical plugin id → root source file); no fixtures, hooks, or `sys.path` setup. Imported as `from conftest import PLUGIN_FILENAMES` (test_imports.py:13); `plugins/__init__.py` is empty.
- Only shared fixture: om/test_model_call.py:56 (autouse, clears `_reasoning_rejections`)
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
- `open_webui.*` fakes are installed into `sys.modules` and purged via `monkeypatch` so they auto-restore (test_host.py:526).
- Every installer test that uploads drives `main()` and every step function through an in-process `FakeApi` at the installer's own `api` seam (`test_install.py:174`, `fake_api(host="0.13.3")` at :278; pass `host="0.12.3"` for the older API shape, where `/update` still applies `access_grants` and tools have no toggle) — no sockets. `test_tls` keeps a live socket (the real self-signed-TLS block, :691, server at :708); `test_smoke_subprocess` (:725) spawns a subprocess pointed at a dead port. Keep the surfaces distinct: an in-process `FakeApi` never handshakes, so it cannot test `--ca-bundle` verification, and the socket helper exists for that reason alone.
- Core-bundle tests (`test_install.py:759-895`) cover what actually ships: `--export-dir` written offline (:761), `--no-bundle` uploading plain files (:769, via `fake_api`), determinism + package coverage (:777), the bundle carrying the core version (:786), a `bootstrap.py`-only edit changing the digest (:878), the unchanged-check surviving blob recompression (:885), and `--export-dir` refused with `--uninstall` (:893). The strongest one, `test_bundled_plugins_load_without_the_package_installed` (:866), runs `BUNDLE_PROBE` (:792-863) in a `python -I` subprocess with a `sys.meta_path` blocker hiding any editable install — that is the stock-image path, so do not make the probe importable instead.
- The core is imported by dotted name (`from open_webui_blackhole.config import …`), never by path. Module basenames must stay globally unique because `tests/`, `om/`, and `compile/` have no `__init__.py`.
- Offline by construction: nothing touches a real server or model; the installer's TLS case is skipped when `openssl` is absent.

## COMMANDS
- Full suite: `python -m pytest` from the blackhole root — requires the core to be importable first: `pip install -e open_webui_blackhole` or `PYTHONPATH=open_webui_blackhole`. Otherwise the outer `open_webui_blackhole/` folder shadows it as an empty namespace package (test_imports.py:19-25). `addopts = "-q"` lives in `open_webui_blackhole/pyproject.toml`, which pytest does not discover from the blackhole root.
- Single file / test (standard pytest forms): `python -m pytest tests/test_install.py`, `python -m pytest tests/test_install.py::test_tls`, `-k <expr>`

## ANTI-PATTERNS
- Do not run pytest from inside `open_webui_blackhole/` — the suite lives at the blackhole root.
- Do not import `open_webui` / `open_webui_blackhole.om` at module-import time in a mocked module — load plugin files by path and inject seams instead.
- Do not leave `sys.modules` fakes outside `monkeypatch` / fixture teardown.
- Do not add network or model calls to the suite — live coverage belongs in live_smoke.py only.
- A green run can hide skips — the only three skip sources in the tree: `importorskip("sqlalchemy")` skips all of test_ledger_host_store.py (:22), `importorskip("regex")` skips the four ReDoS tests (test_search.py:386, :396, :413, :440), and TLS skips without `openssl` (test_install.py:697-698) — so a green suite on a machine without openssl has **no** end-to-end TLS coverage at all.
- Existing manual `sys.modules` save/restore (plugins/test_filter.py:1014-1038, test_recall_tool.py:601-613, test_action_event.py:771-793) can leak fakes on mid-test failure — prefer `monkeypatch` in new tests.
- `__version__ == "0.1.1"` is pinned in three places — test_imports.py:31, test_install.py:788-789 (`_BLACKHOLE_BUNDLE_VERSION = (0, 1, 1)`), test_install.py:872 — while pyproject says 0.1.0; a version bump must touch all four.
- Timing-sensitive asserts: test_search.py:391 and :408 (`elapsed < 3.0` against a 10 s watchdog), om/test_model_call.py:720 (`< 2` against a 0.4 s timeout).
- test_config.py is the one file with no module docstring; test_install.py:755 asserts the blackhole root has no `plugins/` directory (the pre-flatten source dir) — unrelated to `tests/plugins/`.
