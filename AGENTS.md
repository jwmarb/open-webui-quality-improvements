# open-webui-quality-improvements — Project Knowledge Base

## OVERVIEW
A collection of four self-contained, drop-in extensions for [Open WebUI](https://github.com/open-webui/open-webui) that give every model on an instance the abilities hosted assistants have: **Inline Visualizer** (charts/diagrams/interactive widgets drawn into the chat, checked in the browser before showing), **Subagents** (specialised agents that run in the background and wake the chat with their answers), **Blackhole** (deterministic context compaction with observational memory for long chats), and **Thinking Slider** (a Thinking slider in the chat toolbar's Model controls, translated per provider by a global filter). They rely only on Open WebUI's own extension points — tools, skills, global filters, workspace models — and install through stdlib-only Python installers that talk to the instance's HTTP API: no shell access on the server, no patched frontend, no `pip install` anywhere. Subagents, Blackhole and Thinking Slider target **Open WebUI 0.12.3** because they use its internals; Inline Visualizer declares 0.10.2.

## STRUCTURE
- `open-webui-inline-visualizer/` — Inline Visualizer: `tool.py`, `filter.py`, `skills/visualize/`, `install.py`, `tests/`
- `open-webui-subagents/` — Subagents: `tool.py`, `filter.py`, `agents/*.md` (editable agent prompts), `install.py`, `tests/`
- `open-webui-blackhole/` — Blackhole: `filter.py`, `tool.py`, `action.py`, `event.py`, `install.py`, core package `open_webui_blackhole/`, `tests/`
- `open-webui-thinking-slider/` — Thinking Slider: `filter.py` (profiles + filter), `install.py` (filter + per-model slider controls), `docs/PROBE.md`, `tests/`
- `README.md` — collection-wide docs: what/why, install steps, troubleshooting, uninstall
- `.env` — root-level dev credential (`OPEN_WEBUI_JWT`); untracked and NOT gitignored (see NOTES)

## WHERE TO LOOK
| Task | Path |
| --- | --- |
| What each extension adds + per-extension docs | `README.md` table, then each extension's `README.md` |
| Install / uninstall an extension | `<ext>/install.py` (`python install.py --base-url … --email …`, `--uninstall`) |
| Blackhole install routes, flags, acceptance checklist | `open-webui-blackhole/INSTALL.md` |
| Run an extension's tests | `<ext>/run_tests.sh` (offline by default; `--live`/`--e2e` variants exist) |
| Extension-specific knowledge | each `<ext>/AGENTS.md` (blackhole has nested ones — see NOTES) |
| Credential setup | `<ext>/.env.example` → `<ext>/.env` (gitignored per folder) |
| Blackhole core package (compaction, ledger, memory workers) | `open-webui-blackhole/open_webui_blackhole/open_webui_blackhole/` |
| Blackhole offline test suite | `open-webui-blackhole/tests/` |
| Subagent design, contracts, plan | `open-webui-subagents/docs/{DESIGN,CONTRACT,PLAN,PROGRESS}.md` |
| Local subagent dev server | `open-webui-subagents/docs/dev-server.sh` |

## CONVENTIONS
- Every subproject is fully self-contained: own `install.py`, `run_tests.sh`, `tests/`, `LICENSE` (MIT), `README.md`, `.env.example`, `docs/`. Work scoped to one folder should not reach into the others.
- Installers use only the Python standard library (nothing to `pip install` on the machine that installs). Credential precedence is **CLI flags > environment variables > `.env`**; a token wins over email+password.
- Each folder keeps its own `.env` (gitignored by the folder's `.gitignore`); the `.env.example` files share one shape: `OPENWEBUI_URL`, `OPENWEBUI_TOKEN`, `OPENWEBUI_EMAIL`, `OPENWEBUI_PASSWORD`, `OPENWEBUI_CA_BUNDLE` (Thinking Slider omits `OPENWEBUI_CA_BUNDLE` and also accepts `OPEN_WEBUI_JWT`).
- Test suites run under the Open WebUI Python environment: every `run_tests.sh` auto-selects `~/.conda/envs/owui/bin/python` when present and honors a `PYTHON=` override (Thinking Slider also falls back to `~/.conda/envs/open-webui`). Inline Visualizer additionally needs `fastapi` + `playwright`/chromium; Subagents needs `pydantic`.
- Installs are idempotent — re-running an installer is safe and keeps changes made in the UI.

## COMMANDS
Install / uninstall (from inside each folder; credentials via flags, env, or the folder `.env`):
- `python install.py --base-url https://chat.example.com --email admin@example.com`
- `python install.py --uninstall --base-url … --email …`
- Subagents: `--keep-builtin` (leave the built-in `delegate_task` on), `--base-model` (agent base model, default qwen3.8-27b)
- Visualizer: `--private` (single-user instance), `--signup` (fresh instance with no users), `--no-filter` (attach the tool per model instead)
- Private-CA instances: `--ca-bundle /etc/ssl/certs/ca-certificates.crt` (see `README.md` troubleshooting)

Tests (offline by default):
- `(cd open-webui-inline-visualizer && ./run_tests.sh)` — unit + render (light/dark) + tool-flow suites; `--e2e [theme]` drives a live instance
- `(cd open-webui-subagents && ./run_tests.sh)` — four offline suites; `--live [MODEL]` and `--restart` add the live suites against `OPENWEBUI_URL` (default http://localhost:3112)
- `(cd open-webui-blackhole && ./run_tests.sh)` — compileall + pytest + mypy on core and plugins
- `(cd open-webui-thinking-slider && ./run_tests.sh)` — offline pytest suite; extra args pass through to pytest (e.g. `./run_tests.sh -k translate`)
- Visualizer and Subagents suites are plain scripts, not pytest: run one with `"$PYTHON" tests/<suite>.py`

## NOTES
- The root `.env` holds `OPEN_WEBUI_JWT` and is **not** gitignored — there is no root `.gitignore`, so `git add .` at the root would commit it.
- No CI config and no root-level build files exist; all tooling lives inside the subprojects.
- Subagents, Blackhole and Thinking Slider pin Open WebUI 0.12.3 (their plugins declare `required_open_webui_version: 0.12.3` in the docstring header at line 5); a host upgrade may break them. The visualizer's `tool.py`/`filter.py` declare 0.10.2.
- Nested knowledge bases:
  - `open-webui-inline-visualizer/AGENTS.md` — Inline Visualizer extension
  - `open-webui-subagents/AGENTS.md` — Subagents extension
  - `open-webui-blackhole/AGENTS.md` — Blackhole plugins, installer, packaging
  - `open-webui-blackhole/open_webui_blackhole/open_webui_blackhole/AGENTS.md` — Blackhole core package
  - `open-webui-blackhole/tests/AGENTS.md` — Blackhole offline test suite
  - `open-webui-thinking-slider/AGENTS.md` — Thinking Slider filter
