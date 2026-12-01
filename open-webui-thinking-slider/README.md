# 🎚️ Thinking Slider

A **Thinking** slider in the Open WebUI chat toolbar for every model whose reasoning can actually be controlled, translated into whichever knob that model's route honours.

## Where it appears

Open WebUI 0.12.3 has a **Model controls** knob (🎛) in the chat input bar, next to the model picker. The installer adds a `Thinking` slider to it on each supported model. Pick a model, click the knob, drag the slider. The choice is remembered **per model** for your account (Open WebUI stores model controls in user settings, not per chat). **Default** resets it.

Until you move the slider nothing extra is sent, so every model keeps its own default behaviour. Open WebUI draws an untouched slider on its first step and labels it *Default*; clicking that first step without dragging selects it.

## Supported models

Profiles are per **route**, not per vendor: the same family behaves differently behind Bedrock, OpenRouter, llama.cpp, or a proxy that strips parameters. Every step was measured on the target instance; the numbers are in [`docs/PROBE.md`](docs/PROBE.md).

| Profile | Models (on the measured instance) | Slider | Sent |
|---|---|---|---|
| `claude` | Claude Opus/Sonnet 4.6–5.5, Haiku 4.5 (Bedrock) | Off · Low · Medium · High · Max | `reasoning_effort` none / low / medium / high / max |
| `openrouter` | GPT-6 Luna, Qwen3.8 Omni Flash, MiMo v2.6 Flash, Claude Haiku 5.5 | Off · Low · Medium · High · Max | `reasoning: {enabled: false}` / `reasoning.effort` low…xhigh |
| `gpt-oss` | gpt-oss-120b | Low · Medium · High | `reasoning_effort` (no Off: `none` is rejected) |
| `deepseek` | DeepSeek v4 Flash / Pro | Off · Low · High · Max | `reasoning_effort` none / low / high / max |
| `qwen3.8-llamacpp` | Qwen3.8 27B (llama.cpp) | Off · Low · Medium · Max | `reasoning_effort` none / low / medium / xhigh (this build rejects `high`) |
| `chat-template` | Qwen3.6 35B, Occamy 1.0, Apodex 1.1 mini (llama.cpp) | Off · On | `chat_template_kwargs.enable_thinking` |
| `spark` | Spark X2.6 4B | Off · Low · High | `reasoning_effort` none / low / high |
| `ling` | Ling 3.1 Flash | Off · On | `reasoning.enabled` |
| `muse` | Muse Spark 1.3 | Low · Medium · High | `reasoning.effort` (reasoning is mandatory: no Off) |
| `gemma` | Gemma 4 31B (Bedrock) | Off · On | `reasoning_effort` none / high (it only thinks when asked) |

**Left out, with the reason:**
- GPT-5.6 Luna/Sol/Terra, Nova Pro, Llama 4 Maverick: the LiteLLM route drops every reasoning parameter (`additional_drop_params`). Change that config first.
- GLM 5.3 Flash: no setting changed its reasoning, and Off is rejected ("Reasoning is mandatory").
- LFM 2.5: nothing turns its reasoning off or scales it.
- Gemma 4 12B: its backend errored on every probe; re-measure before adding.

To support another model, add a rule to `PROFILE_RULES` and, if needed, a profile to `PROFILES` in `filter.py`. Measure it live (method in [`docs/PROBE.md`](docs/PROBE.md)) and re-run the installer.

## How it works

1. Each slider step is a Model-control option whose params are `{"thinking_level": 0-100}`.
2. Open WebUI merges the chosen option into the request as a custom parameter before inlet filters run.
3. The global **Thinking Slider** filter pops `thinking_level`, finds the model's profile from its id, and writes the step's provider params. Dict params (`chat_template_kwargs`, `reasoning`) are merged into what an admin preset already set. `thinking_level` itself never reaches the provider.

## Install

```bash
cd open-webui-thinking-slider
python install.py --base-url https://chat.example.com --token 'eyJ...' --dry-run   # preview, change nothing
python install.py --base-url https://chat.example.com --token 'eyJ...'             # admin JWT or sk- API key
```

Credentials come from flags, then the environment, then `.env` in this folder or the working directory (`OPENWEBUI_URL`, `OPENWEBUI_TOKEN`/`OPEN_WEBUI_JWT`, `OPENWEBUI_EMAIL`, `OPENWEBUI_PASSWORD`, `OPENWEBUI_CA_BUNDLE`). The URL defaults to `http://localhost:8080`. The credential must be an admin's; with `--email` and no password the installer prompts for one.

The installer:
- creates or updates the `thinking_slider_filter` function and makes it active and global. This always happens first, so a slider never reaches a model before the filter does;
- adds or refreshes the `thinking` control on every **served** model that matches a profile. It touches nothing else: other controls, params, sharing, images and active state are kept;
- skips, and says why, any model with no workspace record (save the model once under *Workspace → Models*), any model it cannot write, and any model whose `thinking` control is an admin's own;
- never gives a slider to records built on a base model (agents, presets);
- removes its own slider from a model that no longer matches;
- keeps going when one model fails, reports it, and exits 1.

Re-running is idempotent. Options:
- `--dry-run` previews the changes;
- `--filter-only` installs the filter without sliders;
- `--uninstall` removes every slider the installer added, on any record, including inactive ones, and then the filter. The filter is kept if a slider could not be removed.

## Valves

| Valve | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Off = `thinking_level` is stripped and nothing is translated |
| `excluded_models` | `""` | Comma-separated ids the filter leaves alone (their slider stays visible; delete it under *Workspace → Models*) |
| `debug` | `false` | Log each translation |

## Tests

```bash
./run_tests.sh      # offline: every served id -> profile, every step, rejected values, filter inlet, installer vs a fake API
```

## Requirements

Open WebUI >= 0.12.3, verified on 0.12.3 and 0.13.3 (Model controls with `display: slider`). The filter needs only `pydantic`, which Open WebUI ships; the installer is standard-library Python 3.10+.
