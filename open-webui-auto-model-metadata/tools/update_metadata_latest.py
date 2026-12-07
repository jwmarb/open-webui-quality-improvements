#!/usr/bin/env python3
"""Update metadata with the latest models as of late 2025/early 2026.

This script adds up-to-date model families including reasoning models,
latest generations, and currently trending models.
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Updated metadata with latest models (late 2025/early 2026)
PROVIDER_METADATA = {
    "openai": {
        "o3": {
            "name": "OpenAI: O3",
            "description": "OpenAI's latest reasoning model with advanced problem-solving and chain-of-thought capabilities.",
            "avatar": "./models/openai/default.png"
        },
        "o4-mini": {
            "name": "OpenAI: O4 Mini",
            "description": "Fast, efficient reasoning model. Excellent for math, science, and coding tasks.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4.1": {
            "name": "OpenAI: GPT-4.1",
            "description": "Latest GPT-4 generation with improved performance and efficiency.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4.1-mini": {
            "name": "OpenAI: GPT-4.1 Mini",
            "description": "Fast and cost-effective model for everyday tasks. Great balance of capability and speed.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4.1-nano": {
            "name": "OpenAI: GPT-4.1 Nano",
            "description": "Smallest, fastest model for simple tasks and high-volume applications.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4o": {
            "name": "OpenAI: GPT-4o",
            "description": "Multimodal model with vision and audio capabilities. Versatile for many tasks.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4o-mini": {
            "name": "OpenAI: GPT-4o Mini",
            "description": "Affordable multimodal model. Good for vision and audio tasks on a budget.",
            "avatar": "./models/openai/default.png"
        }
    },
    
    "anthropic": {
        "claude-opus-4": {
            "name": "Anthropic: Claude Opus 4",
            "description": "Anthropic's most capable model. Superior reasoning, coding, and analysis for complex tasks.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-sonnet-4": {
            "name": "Anthropic: Claude Sonnet 4",
            "description": "Balanced performance model. Excellent for coding, analysis, and everyday tasks.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3.7-sonnet": {
            "name": "Anthropic: Claude 3.7 Sonnet",
            "description": "Previous generation with extended thinking capabilities. Strong reasoning model.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3.5-sonnet": {
            "name": "Anthropic: Claude 3.5 Sonnet",
            "description": "Well-established model. Reliable performance across most tasks.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3.5-haiku": {
            "name": "Anthropic: Claude 3.5 Haiku",
            "description": "Fastest Claude model for quick responses and high-volume tasks.",
            "avatar": "./models/anthropic/default.png"
        }
    },
    
    "google": {
        "gemini-2.5-pro": {
            "name": "Google: Gemini 2.5 Pro",
            "description": "Google's latest flagship model with enhanced reasoning and 1M+ token context.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-2.5-flash": {
            "name": "Google: Gemini 2.5 Flash",
            "description": "Fast, efficient model with strong performance. Great for real-time applications.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-2.0-flash": {
            "name": "Google: Gemini 2.0 Flash",
            "description": "Multimodal model with excellent vision and audio capabilities.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-2.0-flash-thinking": {
            "name": "Google: Gemini 2.0 Flash Thinking",
            "description": "Reasoning-enhanced Flash model. Shows chain-of-thought for complex problems.",
            "avatar": "./models/google/gemini.png"
        },
        "gemma-3-27b-it": {
            "name": "Google: Gemma 3 27B Instruct",
            "description": "Latest Gemma model. Strong open-weight performance for research and deployment.",
            "avatar": "./models/google/default.png"
        },
        "gemma-3-12b-it": {
            "name": "Google: Gemma 3 12B Instruct",
            "description": "Mid-size Gemma model. Good balance of capability and efficiency.",
            "avatar": "./models/google/default.png"
        }
    },
    
    "meta": {
        "llama-4-maverick": {
            "name": "Meta: Llama 4 Maverick",
            "description": "Latest Llama model with strong multimodal capabilities and efficient performance.",
            "avatar": "./models/meta/default.png"
        },
        "llama-4-scout": {
            "name": "Meta: Llama 4 Scout",
            "description": "Efficient Llama 4 model with extended context. Great for long documents.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3.3-70b-instruct": {
            "name": "Meta: Llama 3.3 70B Instruct",
            "description": "High-performance 70B model. Excellent reasoning and instruction following.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3.1-405b-instruct": {
            "name": "Meta: Llama 3.1 405B Instruct",
            "description": "Large open model competitive with proprietary models. Strong reasoning.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3.1-70b-instruct": {
            "name": "Meta: Llama 3.1 70B Instruct",
            "description": "Well-established 70B model. Widely used and well-supported.",
            "avatar": "./models/meta/default.png"
        }
    },
    
    "deepseek": {
        "deepseek-r1": {
            "name": "DeepSeek: DeepSeek R1",
            "description": "Advanced reasoning model with transparent chain-of-thought. Strong at complex problems.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-v3.1": {
            "name": "DeepSeek: DeepSeek V3.1",
            "description": "Latest general-purpose model. Improved performance across tasks.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-chat": {
            "name": "DeepSeek: DeepSeek Chat",
            "description": "Reliable chat model. Strong at coding, reasoning, and multilingual tasks.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-coder": {
            "name": "DeepSeek: DeepSeek Coder",
            "description": "Code-specialized model. Excels at programming across multiple languages.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-math": {
            "name": "DeepSeek: DeepSeek Math",
            "description": "Mathematical reasoning specialist. Strong at problem-solving and proofs.",
            "avatar": "./models/deepseek/default.png"
        }
    },
    
    "mistralai": {
        "magistral-small": {
            "name": "Mistral: Magistral Small",
            "description": "Reasoning model with transparent thinking process. Good for complex problems.",
            "avatar": "./models/mistralai/default.png"
        },
        "mistral-large-2": {
            "name": "Mistral: Mistral Large 2",
            "description": "Latest flagship model. Excellent reasoning, code, and multilingual capabilities.",
            "avatar": "./models/mistralai/default.png"
        },
        "mistral-small-latest": {
            "name": "Mistral: Mistral Small",
            "description": "Efficient model for everyday tasks. Good balance of speed and capability.",
            "avatar": "./models/mistralai/default.png"
        },
        "codestral-latest": {
            "name": "Mistral: Codestral",
            "description": "Code generation specialist. Strong at programming tasks across languages.",
            "avatar": "./models/mistralai/default.png"
        },
        "open-mistral-nemo": {
            "name": "Mistral: Mistral Nemo",
            "description": "Open-weight model from Mistral-Nemo collaboration. Good performance for its size.",
            "avatar": "./models/mistralai/default.png"
        }
    },
    
    "microsoft": {
        "phi-4": {
            "name": "Microsoft: Phi-4",
            "description": "Latest Phi model with strong reasoning. Excellent for its size.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-4-mini": {
            "name": "Microsoft: Phi-4 Mini",
            "description": "Compact Phi-4 variant. Efficient for edge deployment and resource-constrained tasks.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-4-reasoning": {
            "name": "Microsoft: Phi-4 Reasoning",
            "description": "Reasoning-enhanced Phi-4. Shows thinking process for complex problems.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-3.5-mini-instruct": {
            "name": "Microsoft: Phi-3.5 Mini Instruct",
            "description": "Well-established small model. Reliable for everyday tasks.",
            "avatar": "./models/microsoft/default.png"
        }
    },
    
    "qwen": {
        "qwen3-235b-a22b": {
            "name": "Qwen: Qwen3 235B A22B",
            "description": "Latest Qwen MoE model with strong reasoning and multilingual capabilities.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen3-32b": {
            "name": "Qwen: Qwen3 32B",
            "description": "Mid-size Qwen3 model. Good balance of capability and efficiency.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen3-8b": {
            "name": "Qwen: Qwen3 8B",
            "description": "Efficient Qwen3 model. Strong performance for its size.",
            "avatar": "./models/qwen/default.png"
        },
        "qwq-32b": {
            "name": "Qwen: QwQ 32B",
            "description": "Reasoning-specialized Qwen model. Shows thinking process for complex problems.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen2.5-72b-instruct": {
            "name": "Qwen: Qwen2.5 72B Instruct",
            "description": "Previous generation large model. Still excellent for many tasks.",
            "avatar": "./models/qwen/default.png"
        }
    },
    
    "z-ai": {
        "glm-z1-air": {
            "name": "Z.ai: GLM-Z1 Air",
            "description": "Reasoning model with transparent thinking. Efficient for complex problems.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4-plus": {
            "name": "Z.ai: GLM-4 Plus",
            "description": "Enhanced GLM-4 model with improved reasoning and multilingual capabilities.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4-air": {
            "name": "Z.ai: GLM-4 Air",
            "description": "Lightweight model for fast inference and cost-effective deployment.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-z1": {
            "name": "Z.ai: GLM-Z1",
            "description": "Full-size reasoning model. Strong at complex problem-solving.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4v": {
            "name": "Z.ai: GLM-4V",
            "description": "Vision-language model. Good for multimodal understanding tasks.",
            "avatar": "./models/z-ai/default.png"
        }
    },
    
    "nousresearch": {
        "hermes-3-llama-3.1-405b": {
            "name": "Nous Research: Hermes 3 405B",
            "description": "Large instruction-tuned model with strong reasoning and creativity.",
            "avatar": "./models/nousresearch/default.png"
        },
        "hermes-3-llama-3.1-70b": {
            "name": "Nous Research: Hermes 3 70B",
            "description": "Balanced model with good instruction following and reasoning.",
            "avatar": "./models/nousresearch/default.png"
        },
        "hermes-3-mixtral-8x22b": {
            "name": "Nous Research: Hermes 3 Mixtral 8x22B",
            "description": "Mixture of experts model. Strong performance with efficient inference.",
            "avatar": "./models/nousresearch/default.png"
        },
        "hermes-2-pro-llama-3-8b": {
            "name": "Nous Research: Hermes 2 Pro 8B",
            "description": "Popular fine-tuned model. Good for chat and instruction following.",
            "avatar": "./models/nousresearch/default.png"
        }
    },
    
    # Additional providers with updated metadata
    "liquidai": {
        "lfm-7b": {
            "name": "Liquid AI: LFM 7B",
            "description": "Efficient language model. Good balance of size and capability.",
            "avatar": "./models/liquidai/default.png"
        },
        "lfm-3b": {
            "name": "Liquid AI: LFM 3B",
            "description": "Smallest Liquid model for edge deployment and resource-constrained environments.",
            "avatar": "./models/liquidai/default.png"
        },
        "lfm-40b": {
            "name": "Liquid AI: LFM 40B",
            "description": "Large Liquid model with strong performance for complex tasks.",
            "avatar": "./models/liquidai/default.png"
        }
    },
    
    "ibm": {
        "granite-3.0-8b-instruct": {
            "name": "IBM: Granite 3.0 8B Instruct",
            "description": "IBM's efficient instruction-tuned model for enterprise tasks.",
            "avatar": "./models/ibm/default.png"
        },
        "granite-3.0-2b-instruct": {
            "name": "IBM: Granite 3.0 2B Instruct",
            "description": "Smallest Granite model for resource-constrained environments.",
            "avatar": "./models/ibm/default.png"
        },
        "granite-20b-code-instruct": {
            "name": "IBM: Granite 20B Code Instruct",
            "description": "Code-specialized Granite model for programming tasks.",
            "avatar": "./models/ibm/default.png"
        }
    },
    
    "allenai": {
        "olmo-2-13b-instruct": {
            "name": "AllenAI: OLMo 2 13B Instruct",
            "description": "Fully open model with training data and code released. Strong research model.",
            "avatar": "./models/allenai/default.png"
        },
        "olmo-2-7b-instruct": {
            "name": "AllenAI: OLMo 2 7B Instruct",
            "description": "Smaller OLMo model, fully open and research-friendly.",
            "avatar": "./models/allenai/default.png"
        }
    },
    
    "nvidia": {
        "nemotron-4-340b": {
            "name": "NVIDIA: Nemotron-4 340B",
            "description": "NVIDIA's large language model for research and enterprise applications.",
            "avatar": "./models/nvidia/default.png"
        },
        "nemotron-4-15b": {
            "name": "NVIDIA: Nemotron-4 15B",
            "description": "Medium-sized Nemotron model, efficient for various tasks.",
            "avatar": "./models/nvidia/default.png"
        },
        "mamba-8b": {
            "name": "NVIDIA: Mamba 8B",
            "description": "State space model architecture, efficient alternative to transformers.",
            "avatar": "./models/nvidia/default.png"
        }
    },
    
    "rekaai": {
        "reka-flash-2": {
            "name": "Reka AI: Reka Flash 2",
            "description": "Reka's fast multimodal model. Good for real-time applications.",
            "avatar": "./models/rekaai/default.png"
        },
        "reka-core-2": {
            "name": "Reka AI: Reka Core 2",
            "description": "Reka's most capable model with strong multimodal understanding.",
            "avatar": "./models/rekaai/default.png"
        },
        "reka-edge-2": {
            "name": "Reka AI: Reka Edge 2",
            "description": "Efficient Reka model for edge deployment.",
            "avatar": "./models/rekaai/default.png"
        }
    },
    
    "openbmb": {
        "minicpm-v": {
            "name": "OpenBMB: MiniCPM-V",
            "description": "Vision-language model from OpenBMB. Good for multimodal tasks on edge devices.",
            "avatar": "./models/openbmb/default.png"
        },
        "minicpm-m": {
            "name": "OpenBMB: MiniCPM-M",
            "description": "Medium-sized MiniCPM model with good performance.",
            "avatar": "./models/openbmb/default.png"
        }
    },
    
    "jinaai": {
        "jina-embeddings-v3": {
            "name": "Jina AI: Jina Embeddings V3",
            "description": "State-of-the-art embedding model for retrieval and RAG applications.",
            "avatar": "./models/jinaai/default.png"
        },
        "jina-reranker-v2": {
            "name": "Jina AI: Jina Reranker V2",
            "description": "Reranking model for improving retrieval accuracy.",
            "avatar": "./models/jinaai/default.png"
        }
    },
    
    "minimax": {
        "minimax-text-01": {
            "name": "MiniMax: Text-01",
            "description": "MiniMax's text model with strong multilingual capabilities.",
            "avatar": "./models/minimax/default.png"
        },
        "abab6.5s-chat": {
            "name": "MiniMax: Abab 6.5S Chat",
            "description": "MiniMax's chat-optimized model. Good for conversational applications.",
            "avatar": "./models/minimax/default.png"
        }
    },
    
    "xiaomi-mimo": {
        "mimo-7b-chat": {
            "name": "Xiaomi: MiMo 7B Chat",
            "description": "Xiaomi's chat-optimized model for conversational tasks.",
            "avatar": "./models/xiaomi-mimo/default.png"
        }
    },
    
    "stepfun": {
        "step-2-16k": {
            "name": "StepFun: Step-2 16K",
            "description": "StepFun's model with extended context window for long documents.",
            "avatar": "./models/stepfun/default.png"
        },
        "step-1-128k": {
            "name": "StepFun: Step-1 128K",
            "description": "StepFun model with very long context support.",
            "avatar": "./models/stepfun/default.png"
        }
    },
}

# Providers that need placeholder metadata (less well-known)
PLACEHOLDER_PROVIDERS = {
    "accio-lab": "Accio Lab",
    "ai21": "AI21 Labs",
    "apodex": "Apodex",
    "crownelius": "Crownelius",
    "deepreinforce": "Deep Reinforce",
    "inclusionai": "Inclusion AI",
    "jackrong": "Jackrong",
    "kwaipilot": "Kwaipilot",
    "lg-ai": "LG AI",
    "nex-agi": "Nex AGI",
    "open-r1": "Open-R1",
    "ornith-ai": "Ornith AI",
    "peculiar-ragdoll": "Peculiar Ragdoll",
    "poolside": "Poolside",
    "reflection": "Reflection",
    "ricursiveai": "Ricursive AI",
    "shisaai": "Shisa AI",
    "tesslate": "Tesslate",
    "thinkingmachines": "Thinking Machines",
    "xhtoken": "XHToken",
    "yuxinlu1": "Yuxinlu",
}

def update_metadata():
    """Update metadata.json files for all providers."""
    updated = 0
    skipped = 0
    
    # Update providers with comprehensive metadata
    for provider, models in PROVIDER_METADATA.items():
        metadata_path = MODELS_DIR / provider / "metadata.json"
        
        if not metadata_path.parent.exists():
            print(f"skip  {provider}: directory does not exist")
            skipped += 1
            continue
        
        # Write metadata.json
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump(models, f, indent=2, ensure_ascii=False)
            f.write('\n')
        
        print(f"update {provider}/metadata.json: {len(models)} models")
        updated += 1
    
    # Update placeholder providers
    for provider, display_name in PLACEHOLDER_PROVIDERS.items():
        metadata_path = MODELS_DIR / provider / "metadata.json"
        
        if not metadata_path.parent.exists():
            print(f"skip  {provider}: directory does not exist")
            skipped += 1
            continue
        
        # Create minimal metadata
        models = {
            "default": {
                "name": f"{display_name}: Default Model",
                "description": f"{display_name} model. Update metadata.json with specific model details.",
                "avatar": f"./models/{provider}/default.png"
            }
        }
        
        # Write metadata.json
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump(models, f, indent=2, ensure_ascii=False)
            f.write('\n')
        
        print(f"update {provider}/metadata.json: placeholder")
        updated += 1
    
    print(f"\nDone: {updated} updated, {skipped} skipped")
    return 0

if __name__ == "__main__":
    raise SystemExit(update_metadata())
