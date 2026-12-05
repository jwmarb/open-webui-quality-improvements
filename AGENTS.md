# open-webui-quality-improvements — Project Knowledge Base

## OVERVIEW
A collection of four self-contained, drop-in extensions for [Open WebUI](https://github.com/open-webui/open-webui) that give every model on an instance the abilities hosted assistants have: **Inline Visualizer** (charts/diagrams/interactive widgets drawn into the chat, checked in the browser before showing; now deprecated — superseded by Open WebUI's native Visualizations tool, v0.13.4+, folder moved to `deprecated/`), **Subagents** (specialised agents that run in the background and wake the chat with their answers), **Blackhole** (deterministic context compaction with observational memory for long chats), and **Thinking Slider** (a Thinking slider in the chat toolbar's Model controls, translated per provider by a global filter). They rely only on Open WebUI's own extension points — tools, skills, global filters, workspace models — and install through stdlib-only Python installers that talk to the instance's HTTP API: no shell access on the server, no patched frontend, no `pip install` anywhere. Subagents, Blackhole and Thinking Slider require **Open WebUI >= 0.12.3**, verified on 0.12.3 and 0.13.3, because they use its internals; Inline Visualizer declares 0.10.2. The installers handle 0.13.3's collection-wide changes: tool/skill sharing goes through the dedicated `/api/v1/{tools,skills}/id/{id}/access/update` endpoint (the UPDATE endpoints ignore `access_grants`), and tools have `is_active`, so a re-run re-enables a tool an admin had switched off via `/toggle`.

## STRUCTURE
- `deprecated/` — deprecated extensions kept for existing installs; still detected and removable via `uninstall.py`
- `deprecated/open-webui-inline-visualizer/` — Inline Visualizer: `tool.py`, `filter.py`, `skills/visualize/`, `install.py`, `tests/` — **deprecated**: superseded by Open WebUI's native Visualizations built-in tool (v0.13.4+)
- `open-webui-subagents/` — Subagents: `tool.py`, `filter.py`, `agents/*.md` (editable agent prompts), `install.py`, `tests/`
- `open-webui-blackhole/` — Blackhole: `filter.py`, `tool.py`, `action.py`, `event.py`, `install.py`, core package `open_webui_blackhole/`, `tests/`
- `open-webui-thinking-slider/` — Thinking Slider: `filter.py` (profiles + filter), `install.py` (filter + per-model slider controls), `docs/PROBE.md`, `tests/`
- `uninstall.py` — the collection uninstaller: detects which of the four are installed on a remote instance, lets the user pick, and removes them (JSON backup + `--restore`)
- `tests/test_uninstall.py` — its offline suite (plain script, in-process `FakeApi`, no server)
- `docs/UNINSTALL.md` — uninstaller guide: detection probes, the keep-config split, removal order, flags, backup format
- `README.md` — collection-wide docs: what/why, install steps, troubleshooting, uninstall
- `CONTEXT.md` — domain glossary (host + Subagents terms, existing seams, **target** seams) and the design vocabulary every doc uses
- `docs/adr/` — accepted ADRs: 0001 installers are vendored copies, 0002 tolerant read / single write format, 0003 the uninstaller imports the canonical plumbing
- `docs/DEEPENING-PLAN.md` — wave-by-wave architecture refactor plan (waves 0–4) and its current status
- `docs/superpowers/` — agent-authored implementation plan + design spec for a `model-autoconfig` skill (`plans/`, `specs/`); not yet implemented — no `open-webui-model-autoconfig/` folder exists
- `.env` — root-level dev credential (`OPEN_WEBUI_JWT`); ignored by the root `.gitignore`, never commit it
- `.gitignore` — `__pycache__/`, `*.pyc`, the root `.env`, `owui-uninstall-backup-*.json` (backup files hold decrypted valves that can carry provider API keys), and `.firecrawl/`

## WHERE TO LOOK
| Task | Path |
| --- | --- |
| What each extension adds + per-extension docs | `README.md` table, then each extension's `README.md` |
| Install / uninstall an extension | `<ext>/install.py` (`python install.py --base-url … --email …`, `--uninstall`) |
| Uninstall any/all extensions from a live instance | `uninstall.py` (see `docs/UNINSTALL.md`) |
| What the uninstaller detects, keeps, deletes and backs up | `docs/UNINSTALL.md` |
| Run the uninstaller's tests | `python tests/test_uninstall.py` |
| Blackhole install routes, flags, acceptance checklist | `open-webui-blackhole/INSTALL.md` |
| Run an extension's tests | `<ext>/run_tests.sh` (offline by default; `--live`/`--e2e` variants exist) |
| Extension-specific knowledge | each `<ext>/AGENTS.md` (blackhole has nested ones — see NOTES) |
| Credential setup | `<ext>/.env.example` → `<ext>/.env` (gitignored per folder) |
| Blackhole core package (compaction, ledger, memory workers) | `open-webui-blackhole/open_webui_blackhole/open_webui_blackhole/` |
| Blackhole offline test suite | `open-webui-blackhole/tests/` |
| Subagent design, contracts, plan | `open-webui-subagents/docs/{DESIGN,CONTRACT,PLAN,PROGRESS}.md` |
| Local subagent dev server | `open-webui-subagents/docs/dev-server.sh` |
| What a domain/seam term means; whether a module is real or **target** | `CONTEXT.md` |
| Why installers duplicate ~900 lines / why readers accept old shapes | `docs/adr/0001-*.md`, `docs/adr/0002-*.md` |
| Why the uninstaller imports the installers instead of copying the block | `docs/adr/0003-*.md` |
| Which refactor wave is landed / next | `docs/DEEPENING-PLAN.md` (header status paragraph + "Order at a glance") |

## CONVENTIONS
- Every subproject is fully self-contained: own `install.py`, `run_tests.sh`, `tests/`, `LICENSE` (MIT), `README.md`, `.env.example`, `docs/`. Work scoped to one folder should not reach into the others.
- Installers use only the Python standard library (nothing to `pip install` on the machine that installs). Credential precedence is **CLI flags > environment variables > `.env`**; a token wins over email+password.
- Each folder keeps its own `.env` (gitignored by the folder's `.gitignore`); the `.env.example` files share one shape: `OPENWEBUI_URL`, `OPENWEBUI_TOKEN`, `OPENWEBUI_EMAIL`, `OPENWEBUI_PASSWORD`, `OPENWEBUI_CA_BUNDLE` (Thinking Slider omits `OPENWEBUI_CA_BUNDLE` and also accepts `OPEN_WEBUI_JWT`).
- Test suites run under the Open WebUI Python environment: every `run_tests.sh` auto-selects `~/.conda/envs/owui/bin/python` when present and honors a `PYTHON=` override (Thinking Slider also falls back to `~/.conda/envs/open-webui`). Inline Visualizer additionally needs `fastapi` + `playwright`/chromium; Subagents needs `pydantic`.
- Installs are idempotent — re-running an installer is safe and keeps changes made in the UI.
- The shared credential/HTTP/TLS block in the four `install.py` files is a **vendored copy** by decision (ADR-0001): fix a bug in it in all four, and keep each folder's credential-precedence test green; never extract a shared module.
- Persisted state (`chat.meta.subagent_runs`, Blackhole ledger tables) is read tolerantly and written in one format; no install-time migrations (ADR-0002).
- `uninstall.py` is the one collection-wide tool that depends on the folders: it imports each `<ext>/install.py` (constants only, no CLI) for the resource ids and ownership rules, and calls the canonical (subagents) copy for auth/HTTP/TLS — no fifth copy of the block (ADR-0003). `check_registry()` fails the run when an installer renames a resource or a helper the uninstaller calls; update `EXTENSIONS` in `uninstall.py` instead.
- The uninstaller splits every extension into **runtime** objects (tool, filter/action/event, per-model `thinking` control — always removed) and **configuration** objects (the `visualize` skill, the `subagent-*` agent models — kept unless `--remove-config`). Removal order is controls → functions → tools → skills → models; a slider that cannot be detached keeps its filter and the run exits 1.
- Docs use the `CONTEXT.md` vocabulary (*module, interface, seam, adapter, depth…*); never call a **target** seam by name for code that has not landed.

## COMMANDS
Uninstall (from the repository root; credentials via flags, env, or any `.env`):
- `python uninstall.py --base-url https://chat.example.com --email admin@example.com` — interactive: detect, pick, keep-or-remove config
- `python uninstall.py … --list` / `--select 1,3` / `--all` / `--remove-config` / `--dry-run` / `--yes`
- `python uninstall.py … --restore owui-uninstall-backup-<ts>.json` — rebuild what a backup holds
- `--id-prefix PREFIX` for a prefixed install; `--extensions-root DIR` when not run from the checkout

Install / uninstall one extension (from inside each folder; credentials via flags, env, or the folder `.env`):
- `python install.py --base-url https://chat.example.com --email admin@example.com`
- `python install.py --uninstall --base-url … --email …`
- Subagents: `--keep-builtin` (leave the built-in `delegate_task` on), `--base-model` (agent base model, default qwen3.8-27b)
- Visualizer: `--private` (single-user instance), `--signup` (fresh instance with no users), `--no-filter` (attach the tool per model instead)
- Private-CA instances: `--ca-bundle /etc/ssl/certs/ca-certificates.crt` (see `README.md` troubleshooting)

Tests (offline by default):
- `(cd deprecated/open-webui-inline-visualizer && ./run_tests.sh)` — unit + render (light/dark) + tool-flow suites; `--e2e [theme]` drives a live instance
- `(cd open-webui-subagents && ./run_tests.sh)` — py_compile + pyflakes undefined-name gate (skipped if pyflakes is absent) + four offline suites; `--live [MODEL]` adds live_smoke + live_steering, `--restart` also kills/restarts the dev server (default `OPENWEBUI_URL` http://localhost:3112)
- `(cd open-webui-blackhole && bash run_tests.sh)` — compileall + pytest + mypy on core and plugins; the script is mode 644, so `./run_tests.sh` fails — and it needs the core installed first (see `open-webui-blackhole/AGENTS.md`)
- `(cd open-webui-thinking-slider && ./run_tests.sh)` — offline `pytest -v`; extra args pass through (e.g. `./run_tests.sh -k translate`)
- Visualizer and Subagents suites are plain scripts, not pytest: run one with `"$PYTHON" tests/<suite>.py`
- `python tests/test_uninstall.py` — the collection uninstaller's plain-script suite (in-process fake host; pyflakes-clean). Use `~/.conda/envs/open-webui/bin/python` on this machine.

## ANTI-PATTERNS
- The root `.env` holds `OPEN_WEBUI_JWT`. A root `.gitignore` (added with the uninstaller) ignores it, `__pycache__/`, `*.pyc`, `owui-uninstall-backup-*.json` and `.firecrawl/`, but the file itself must never be committed — check `git status` before `git add .`.
- No CI config exists. The root holds the collection-wide tooling — `uninstall.py`, `tests/test_uninstall.py`, `docs/UNINSTALL.md` — plus the root docs (`docs/adr/`, `docs/DEEPENING-PLAN.md`, `docs/superpowers/`) and the root `.env`/`.gitignore`; everything else lives inside its subproject.
- On this machine `~/.conda/envs/owui` does not exist (`~/.conda/envs/open-webui` does), so every `run_tests.sh` except Thinking Slider's falls back to `python3` — pass `PYTHON=~/.conda/envs/open-webui/bin/python` explicitly.
- `.firecrawl/` at the root is scratch output, not part of the project; it is ignored by the root `.gitignore`.
- Subagents, Blackhole and Thinking Slider require Open WebUI >= 0.12.3, verified on 0.12.3 and 0.13.3 (their plugins declare `required_open_webui_version: 0.12.3` in the docstring header at line 5); a host upgrade may break them. The visualizer's `tool.py`/`filter.py` declare 0.10.2.
- Root `docs/` holds only collection-wide documents (`DEEPENING-PLAN.md`, `UNINSTALL.md`, `adr/`, `superpowers/`); project status and design notes belong in the owning folder (e.g. `open-webui-subagents/docs/PLAN.md`, `deprecated/open-webui-inline-visualizer/docs/PROGRESS.md`) — don't add subproject docs at the root. `docs/superpowers/` holds an agent-authored implementation plan + design spec for a `model-autoconfig` skill that is not yet implemented (no `open-webui-model-autoconfig/` folder exists).
- Nested knowledge bases (a child tier covers its own files — do not restate its details at the root):
  - `deprecated/open-webui-inline-visualizer/AGENTS.md` — Inline Visualizer extension
  - `open-webui-subagents/AGENTS.md` — Subagents extension
  - `open-webui-blackhole/AGENTS.md` — Blackhole plugins, installer, packaging
  - `open-webui-blackhole/open_webui_blackhole/open_webui_blackhole/AGENTS.md` — Blackhole core package
  - `open-webui-blackhole/tests/AGENTS.md` — Blackhole offline test suite
  - `open-webui-thinking-slider/AGENTS.md` — Thinking Slider filter
