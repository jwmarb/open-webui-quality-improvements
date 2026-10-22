<h1 align="center">
  Open WebUI Quality Improvements ✨
</h1>
<p align="center">
  A <strong>collection of drop-in extensions</strong> that give <em>every model in Open WebUI the abilities the hosted assistants have</em>: inline visuals, background subagents, and long-chat context management.
</p>

<div align="center">
  <img src="open-webui-subagents/assets/preview-parent.png" width="33%">
  <img src="open-webui-subagents/assets/preview-panel.png" width="33%">
  <img src="open-webui-subagents/assets/preview-session.png" width="33%">
</div>

<br>

## What is this?

This repository collects self-contained improvements for [Open WebUI](https://github.com/open-webui/open-webui). Each one lives in its own folder and has its own installer. The installer talks to your instance over its HTTP API, so you don't need shell access to the server or a patched frontend. You can install them separately or together.

| Improvement | What it adds | Docs |
| --- | --- | --- |
| 📊 **Inline Visualizer** | Charts, diagrams and interactive widgets drawn straight into the chat, checked in your browser before they're shown | [`open-webui-inline-visualizer/`](open-webui-inline-visualizer/README.md) |
| 🧵 **Subagents** | Specialised agents that run in the background, can be steered while they work, and wake your chat with their answers | [`open-webui-subagents/`](open-webui-subagents/README.md) |
| 🕳️ **Blackhole** | Deterministic context compaction with observational memory — keeps long chats inside the model's context window without losing what was said | [`open-webui-blackhole/`](open-webui-blackhole/README.md) |

## Why Use This? 🤔

Out of the box, an Open WebUI model answers in markdown, does all the work in one blocking turn, and loses the early parts of a long chat when it overflows the context window. Claude and ChatGPT can draw a live chart in the reply, hand a task to a helper and carry on, and keep a long conversation in view. These extensions bring those abilities to whichever model you pick, local or hosted. They rely only on Open WebUI's own extension points: tools, skills, global filters and workspace models.

## How to Install ⚡

### Prerequisites 📦

- A running [Open WebUI](https://github.com/open-webui/open-webui) instance. Subagents and Blackhole target **0.12.3**, because they use Open WebUI's internals.
- An **admin** credential for that instance: email and password, a JWT, or an API key (`sk-...`).
- [Python](https://www.python.org/) 3 on the machine you install from. The installers use only the standard library, so there's nothing to `pip install` (Blackhole's core package is the one exception — it goes into the backend's Python, see §5).
- [Git](https://git-scm.com/) to clone this repository.
- A model with **native tool calling**, for the best results with each extension.

### 1. Clone the repository

```sh
git clone https://github.com/jwmarb/open-webui-quality-improvements.git
cd open-webui-quality-improvements
```

### 2. Get an admin credential

Choose one:

| Credential | Where to get it | Use it with |
| --- | --- | --- |
| Email + password | Your admin account | `--email admin@example.com` (you'll be prompted for the password) |
| JWT | Browser devtools → `localStorage.token` while signed in as admin (expires) | `--token "$JWT"` or `OPENWEBUI_TOKEN` |
| API key | *Settings → Account → API Keys* (needs `ENABLE_API_KEYS=true`) | `--token sk-...` or `OPENWEBUI_TOKEN` |

To avoid repeating flags, copy the folder's `.env.example` to `.env` and fill it in. Each installer reads it automatically, and `.env` is gitignored.

```sh
cp open-webui-inline-visualizer/.env.example open-webui-inline-visualizer/.env
cp open-webui-subagents/.env.example open-webui-subagents/.env
cp open-webui-blackhole/.env.example open-webui-blackhole/.env
# then edit OPENWEBUI_URL and OPENWEBUI_TOKEN (or EMAIL/PASSWORD) in each
```

Precedence is **command-line flags > environment variables > `.env`**.

### 3. Install the Inline Visualizer 📊

```sh
cd open-webui-inline-visualizer
python install.py --base-url https://chat.example.com --email admin@example.com
cd ..
```

This creates the `inline_visualizer` tool, the `visualize` skill and a global filter that gives both to every model. It also grants every user read access to them; add `--private` on a single-user instance. Running it again is safe.

**Try it:** start a new chat with any model and ask *"Chart the population of the five largest US cities"* or *"Draw a diagram of how TCP's three-way handshake works."* A live, theme-aware visual should appear in the reply.

### 4. Install Subagents 🧵

```sh
cd open-webui-subagents
python install.py --base-url https://chat.example.com --email admin@example.com
# pick the base model for the agents (default qwen3.8-27b):
#   python install.py ... --base-model gpt-4o
cd ..
```

This creates the `subagents` tool, the `subagents_global` filter and four starter agents: `researcher`, `worker`, `reviewer` and `healthcheck`. It also turns off Open WebUI's built-in `delegate_task`; pass `--keep-builtin` to leave it on. Running it again is safe, and changes you made in the UI are kept.

Optional: turn on **Settings → Interface → iframe Sandbox Allow Same Origin** so the run panel updates live.

**Try it:** ask *"Use the researcher to find out what changed in Python 3.13, then summarise."* Your model delegates the task and ends its turn, and a panel shows the run. When the researcher finishes, your chat wakes up with the answer.

### 5. Install Blackhole 🕳️

```sh
cd open-webui-blackhole
# 1. the core package, into the backend's Python — the Docker image below, or `pip install` into the backend (INSTALL.md §1)
docker build -t open-webui-blackhole:0.12.3 .   # if you are not running the stock image
# 2. the four plugins, via the API
python install.py --base-url https://chat.example.com --email admin@example.com
cd ..
```

This creates the `blackhole_filter`, `blackhole_action` and `blackhole_event` functions and the `blackhole_recall` tool via the API. The Filter and Action are made active and global; the Event just needs to be on. Turn off Open WebUI's built-in context compaction so only one compactor runs.

**Try it:** start a long chat, switch the Blackhole filter on in the chat's input area, then click **Compact now** in the message actions. The reply is still coherent, and *Memory view* shows the observational ledger. `blackhole_recall` lets the model search the full raw history.

### Troubleshooting 🔧

| Symptom | Fix |
| --- | --- |
| `certificate verify failed` | Python uses its own CA store. Pass `--ca-bundle /etc/ssl/certs/ca-certificates.crt` (Debian/Ubuntu) or `--ca-bundle /etc/pki/tls/certs/ca-bundle.crt` (Fedora/RHEL). Use `--insecure` only as a last resort on a trusted network. |
| "not an admin" / 401 | The global filters can only be installed by an admin. Use an admin credential, or pass `--no-filter` to the visualizer installer and attach the tool to each model yourself. |
| API key rejected | Enable `ENABLE_API_KEYS` and check *API key endpoint restrictions*, or use a JWT or a password instead. |
| Fresh instance with no users | Add `--signup` to the visualizer installer on the first run. |
| The model never calls the tools | Use a model with native tool calling, and check that the filter is enabled under *Admin → Functions*. |

### Uninstall

```sh
python open-webui-subagents/install.py --uninstall --base-url https://chat.example.com --email admin@example.com
python open-webui-blackhole/install.py --uninstall --base-url https://chat.example.com --email admin@example.com
```

For the visualizer, delete the tool, skill and filter under *Workspace* and *Admin → Functions*. The [visualizer README](open-webui-inline-visualizer/README.md) covers its options in full.

## Repository Layout 🗂️

```
open-webui-quality-improvements/
├── open-webui-inline-visualizer/   # tool.py, filter.py, skills/visualize/, install.py, tests/
├── open-webui-subagents/           # tool.py, filter.py, agents/*.md, install.py, tests/
└── open-webui-blackhole/           # filter.py, tool.py, action.py, event.py, open_webui_blackhole/, install.py, tests/
```

Each folder is self-contained (own tests, installer, license). Every project has its own `run_tests.sh`:

```sh
(cd open-webui-inline-visualizer && ./run_tests.sh)
(cd open-webui-subagents && ./run_tests.sh)
(cd open-webui-blackhole && ./run_tests.sh)
```

## License 📜

Each project is licensed under the MIT License - see [`open-webui-inline-visualizer/LICENSE`](open-webui-inline-visualizer/LICENSE), [`open-webui-subagents/LICENSE`](open-webui-subagents/LICENSE) and [`open-webui-blackhole/LICENSE`](open-webui-blackhole/LICENSE) for details.

---

Created with ❤️ by Joseph Marbella
