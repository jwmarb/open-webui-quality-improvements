# Thinking-control probe — the target instance (Open WebUI 0.12.3 → LiteLLM), 2026-10-25

Method: one fixed multi-step maths prompt (and a harder one for the scaling runs) sent
straight to LiteLLM `/v1/chat/completions` with the same top-level keys Open WebUI forwards
(`OpenAIChatCompletionForm` is `extra='allow'`). Reasoning measured as
`usage.completion_tokens_details.reasoning_tokens` and the length of `reasoning_content`.
Routing read from LiteLLM `/v1/model/info` (`litellm_params`).

"Off works" = reasoning drops to 0/None. "Scales" = higher level → more reasoning on the hard prompt.

| Model | Route | Knob that works | Off | Scales | Accepted levels |
|---|---|---|---|---|---|
| claude-opus-4.6 / 5 / 5.5, sonnet-4.6 / 5 / 5.5, haiku-4.5 | Bedrock via genai (`allowed_openai_params: reasoning_effort`) | `reasoning_effort` | `none` ✔ (opus-5: ✘ once) | ✔ low<medium<high<max (opus-5.5: 173/183/306/1385) | none low medium high xhigh max |
| claude-haiku-5.5 | OpenRouter | `reasoning_effort` / `reasoning.effort` | `none` ✔ | weak; low/minimal = off | none low medium high xhigh |
| gpt-oss-120b | Bedrock via genai | `reasoning_effort` | ✘ (`none` → 400) | ✔ low 2753 / med 4106 / high 4108 | low medium high |
| deepseek-v4-flash / -pro | DeepSeek API | `reasoning_effort` | `none` ✔ | weak (flash 5733/6804/7078 low/high/max) | none low medium high xhigh max |
| qwen3.8-27b | llama.cpp eagle (`allowed_openai_params: reasoning_effort`) | `reasoning_effort`; `chat_template_kwargs.enable_thinking=false` | ✔ both | ✔ xhigh > low/medium | **none low medium xhigh** (high/minimal → 400) |
| qwen3.6-35b-a3b | llama.cpp hornet (no allowed params) | `chat_template_kwargs.enable_thinking` | `enable_thinking=false` ✔; `reasoning_effort=none` ✘ (more thinking) | ✘ | off / on |
| occamy-1.0, spark-x2.6-4b, apodex-1.1-mini | llama.cpp hornet / eagle | `enable_thinking=false` and `reasoning_effort=none` | ✔ both | spark ✔ (low 1425 / high 2221); occamy/apodex ✘ | off / on (spark: off/low/high) |
| gpt-6-luna | OpenRouter | `reasoning.effort` | `reasoning.enabled=false` ✔ | ✔ low 1234 / med 2053 / xhigh 3535 | off low medium high xhigh |
| qwen3.8-omni-flash | OpenRouter | `reasoning.effort` | `reasoning.enabled=false` ✔ | ✔ low 6678 / high 8630 / xhigh 18183 | off low medium high xhigh |
| mimo-v2.6-flash | OpenRouter | `reasoning.effort` (default is **off**) | ✔ | ✔ low 8318 / med 13696 / high 18872 | off low medium high xhigh |
| ling-3.1-flash | OpenRouter | `reasoning_effort=none` / `reasoning.enabled=false` | ✔ | ✘ | off / on |
| glm-5.3-flash | OpenRouter | `reasoning.effort` | ✘ ("Reasoning is mandatory") | ✘ noisy (low 4059/912/1485 vs high 1929/2370/1956) | — |
| muse-spark-1.3 | OpenRouter | `reasoning.effort` | ✘ (mandatory) | ✔ low 4130/3297/5332 vs high 6761/8913/6531 | low medium high |
| gpt-5.6-luna / sol / terra | genai, `additional_drop_params: reasoning_effort, reasoning, thinking, effort` | none — LiteLLM strips every knob | — | — | — |
| nova-pro-v1, llama4-maverick | genai, same drop list | none (not reasoning models) | — | — | — |
| gemma-4-31b | genai | `reasoning_effort=high/xhigh` turns thinking on (`reasoning_content` only, `reasoning_tokens` 0) | default off; low/medium/none = off | on/off only | off / on |
| gemma-4-12b-it | llama.cpp hornet | — (backend 500 on every request during the probe) | ? | ? | not added |
| lfm-2.5-24b-a2b | llama.cpp hornet | nothing turns thinking off | ✘ | ✘ | — |

Notes
- Through Open WebUI, `reasoning_effort` is passed as-is; `reasoning` (OpenRouter object) also passes
  (extra='allow'), LiteLLM forwards it to OpenRouter.
- A raw Anthropic `thinking` block is dropped/ignored on every Claude route.
