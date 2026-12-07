#!/usr/bin/env python3
"""Update metadata with top models from Artificial Analysis leaderboard.

Based on Artificial Analysis Intelligence Index and other benchmarks.
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Top models from Artificial Analysis (as of latest data)
ARTIFICIAL_ANALYSIS_MODELS = {
    "anthropic": {
        "claude-fable-5.2-max": {
            "name": "Anthropic: Claude Fable 5.2 (Max)",
            "description": "Anthropic's highest intelligence model. Top performer on Artificial Analysis Intelligence Index.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-fable-5.2-xhigh": {
            "name": "Anthropic: Claude Fable 5.2 (xHigh)",
            "description": "High-performance Claude Fable variant with extended reasoning capabilities.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-fable-5.2-high": {
            "name": "Anthropic: Claude Fable 5.2 (High)",
            "description": "Balanced Claude Fable model with strong reasoning and performance.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-opus-5.5-max": {
            "name": "Anthropic: Claude Opus 5.5 (Max)",
            "description": "Anthropic's most capable model for complex reasoning and analysis tasks.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-sonnet-5.5-max": {
            "name": "Anthropic: Claude Sonnet 5.5 (Max)",
            "description": "Latest Claude Sonnet with enhanced performance across tasks.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-haiku-5.5-max": {
            "name": "Anthropic: Claude Haiku 5.5 (Max)",
            "description": "Fastest Claude model for quick responses and high-volume tasks.",
            "avatar": "./models/anthropic/default.png"
        }
    },
    
    "openai": {
        "gpt-6.2-astra-max": {
            "name": "OpenAI: GPT-6.2 Astra (Max)",
            "description": "OpenAI's latest high-intelligence model. Top performer on Artificial Analysis.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6-luna-low": {
            "name": "OpenAI: GPT-6 Luna (Low)",
            "description": "Fastest model with lowest time per task (0.4 min). Excellent for speed-critical applications.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6-luna-non-reasoning": {
            "name": "OpenAI: GPT-6 Luna (Non-Reasoning)",
            "description": "Non-reasoning variant optimized for speed and efficiency.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6-luna-max": {
            "name": "OpenAI: GPT-6 Luna (Max)",
            "description": "Maximum performance variant of GPT-6 Luna.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6.1-terra-low": {
            "name": "OpenAI: GPT-6.1 Terra (Low)",
            "description": "Fast model with low time per task (1.3 min). Good balance of speed and capability.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6.1-terra-max": {
            "name": "OpenAI: GPT-6.1 Terra (Max)",
            "description": "Maximum performance variant of GPT-6.1 Terra.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6-sol-daybreak-blue-max": {
            "name": "OpenAI: GPT-6 Sol (Daybreak Blue, Max)",
            "description": "Specialized GPT-6 Sol variant with 1M context window. Largest context among OpenAI models.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-6.2-sol-max": {
            "name": "OpenAI: GPT-6.2 Sol (Max)",
            "description": "Latest GPT-6.2 Sol with maximum performance capabilities.",
            "avatar": "./models/openai/default.png"
        }
    },
    
    "google": {
        "gemini-3.5-flash-lite": {
            "name": "Google: Gemini 3.5 Flash-Lite",
            "description": "Fast and efficient Gemini model with low latency. Good for real-time applications.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-4-neon-xhigh": {
            "name": "Google: Gemini 4 Neon (xHigh)",
            "description": "High-performance Gemini 4 variant with extended capabilities.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-4-carbon-high": {
            "name": "Google: Gemini 4 Carbon (High)",
            "description": "Balanced Gemini 4 model with strong performance.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-4-hydrogen-xhigh": {
            "name": "Google: Gemini 4 Hydrogen (xHigh)",
            "description": "High-performance Gemini 4 Hydrogen variant.",
            "avatar": "./models/google/gemini.png"
        },
        "gemma-4-31b": {
            "name": "Google: Gemma 4 31B",
            "description": "Latest Gemma open-weight model. Strong performance for its size.",
            "avatar": "./models/google/default.png"
        }
    },
    
    "meta": {
        "llama-4-scout": {
            "name": "Meta: Llama 4 Scout",
            "description": "Llama 4 model with massive 10M token context window. Largest context among all models.",
            "avatar": "./models/meta/default.png"
        },
        "muse-wonder-max": {
            "name": "Meta: Muse Wonder (Max)",
            "description": "Meta's high-performance Muse model with maximum capabilities.",
            "avatar": "./models/meta/default.png"
        },
        "muse-wonder-high": {
            "name": "Meta: Muse Wonder (High)",
            "description": "High-performance Muse Wonder variant.",
            "avatar": "./models/meta/default.png"
        },
        "muse-ember-max": {
            "name": "Meta: Muse Ember (Max)",
            "description": "Meta's Muse Ember model with maximum performance.",
            "avatar": "./models/meta/default.png"
        }
    },
    
    "deepseek": {
        "deepseek-v4.1-flash-1017-non-reasoning": {
            "name": "DeepSeek: DeepSeek V4.1 Flash 1017 (Non-Reasoning)",
            "description": "Fast DeepSeek model optimized for speed and efficiency.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-v4.1-flash-1017-max": {
            "name": "DeepSeek: DeepSeek V4.1 Flash 1017 (Max)",
            "description": "Maximum performance variant of DeepSeek V4.1 Flash.",
            "avatar": "./models/deepseek/default.png"
        }
    },
    
    "microsoft": {
        "phi-4-multimodal": {
            "name": "Microsoft: Phi-4 Multimodal",
            "description": "Microsoft's multimodal Phi-4 model with very fast time to first token (0.38s).",
            "avatar": "./models/microsoft/default.png"
        }
    },
    
    "cohere": {
        "tiny-aya-global": {
            "name": "Cohere: Tiny Aya Global",
            "description": "Cohere's fastest model with lowest time to first token (0.21s).",
            "avatar": "./models/cohere/default.png"
        },
        "command-a-plus": {
            "name": "Cohere: Command A+",
            "description": "Cohere's Command A+ model. Cost-effective and performant.",
            "avatar": "./models/cohere/default.png"
        }
    },
    
    "celeris": {
        "celeris-1": {
            "name": "Celeris: Celeris-1",
            "description": "Celeris-1 model with fast time to first answer token.",
            "avatar": "./models/celeris/default.png"
        }
    },
    
    "ifm": {
        "k2-horizon-375b-a23b": {
            "name": "IFM: K2 Horizon 375B A23B",
            "description": "Cost-effective model with $0.00 per million tokens. Free tier available.",
            "avatar": "./models/ifm/default.png"
        }
    },
    
    "openbmb": {
        "minicpm5-15b-a2.5b": {
            "name": "OpenBMB: MiniCPM5-15B-A2.5B",
            "description": "Cost-effective MiniCPM model with $0.00 per million tokens.",
            "avatar": "./models/openbmb/default.png"
        }
    },
    
    "minimax": {
        "minimax-m4": {
            "name": "MiniMax: MiniMax-M4",
            "description": "MiniMax's latest M4 model with strong performance.",
            "avatar": "./models/minimax/default.png"
        }
    },
    
    "baidu": {
        "ernie-5.5-flash-preview": {
            "name": "Baidu: ERNIE 5.5 Flash Preview",
            "description": "Baidu's ERNIE 5.5 Flash preview model.",
            "avatar": "./models/baidu/default.png"
        }
    },
    
    "stepfun": {
        "step-5": {
            "name": "StepFun: Step 5",
            "description": "StepFun's latest Step 5 model.",
            "avatar": "./models/stepfun/default.png"
        }
    },
    
    "xai": {
        "grok-4.7-xhigh": {
            "name": "xAI: Grok 4.7 (xHigh)",
            "description": "xAI's Grok 4.7 model with extended capabilities.",
            "avatar": "./models/xai/default.png"
        }
    },
    
    "moonshot": {
        "kimi-k3.1-pro": {
            "name": "Moonshot: Kimi K3.1 Pro",
            "description": "Moonshot's Kimi K3.1 Pro model.",
            "avatar": "./models/moonshot/default.png"
        }
    },
    
    "beam": {
        "beam-1.0": {
            "name": "Beam: Beam 1.0",
            "description": "Beam 1.0 model with strong performance.",
            "avatar": "./models/beam/default.png"
        }
    },
    
    "tencent": {
        "tencent-hy4": {
            "name": "Tencent: Hy4",
            "description": "Tencent's Hy4 model.",
            "avatar": "./models/tencent/default.png"
        }
    },
    
    "qwen": {
        "qwen4-35b-a3b-xhigh": {
            "name": "Qwen: Qwen4 35B A3B (xHigh)",
            "description": "High-performance Qwen4 model with extended capabilities.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen4-max": {
            "name": "Qwen: Qwen4 Max",
            "description": "Maximum performance Qwen4 model.",
            "avatar": "./models/qwen/default.png"
        }
    },
    
    "nvidia": {
        "nemotron-3.5-super-vl": {
            "name": "NVIDIA: Nemotron 3.5 Super VL",
            "description": "NVIDIA's Nemotron 3.5 Super vision-language model.",
            "avatar": "./models/nvidia/default.png"
        }
    },
    
    "mistralai": {
        "mistral-large-4-high": {
            "name": "Mistral: Mistral Large 4 (High)",
            "description": "High-performance Mistral Large 4 model.",
            "avatar": "./models/mistralai/default.png"
        }
    },
    
    "z-ai": {
        "glm-5.4-max": {
            "name": "Z.ai: GLM-5.4 (Max)",
            "description": "Maximum performance GLM-5.4 model.",
            "avatar": "./models/z-ai/default.png"
        }
    },
    
    "thinkingmachines": {
        "inkling-2-small": {
            "name": "Thinking Machines: Inkling 2 Small",
            "description": "Thinking Machines' Inkling 2 Small model.",
            "avatar": "./models/thinkingmachines/default.png"
        }
    }
}

def update_metadata():
    """Update metadata.json files for providers with Artificial Analysis models."""
    updated = 0
    
    for provider, models in ARTIFICIAL_ANALYSIS_MODELS.items():
        metadata_path = MODELS_DIR / provider / "metadata.json"
        
        # Create directory if it doesn't exist
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Load existing metadata if it exists
        existing_metadata = {}
        if metadata_path.exists():
            with open(metadata_path, 'r', encoding='utf-8') as f:
                existing_metadata = json.load(f)
        
        # Merge new models with existing metadata
        merged_metadata = {**existing_metadata, **models}
        
        # Write merged metadata
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump(merged_metadata, f, indent=2, ensure_ascii=False)
            f.write('\n')
        
        print(f"update {provider}/metadata.json: added {len(models)} models from Artificial Analysis")
        updated += 1
    
    print(f"\nDone: updated {updated} providers with Artificial Analysis top models")
    return 0

if __name__ == "__main__":
    raise SystemExit(update_metadata())
