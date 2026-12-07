#!/usr/bin/env python3
"""Research and add metadata for popular model families across all providers.

This script updates metadata.json files with popular models for each provider,
based on HuggingFace and OpenRouter popularity.
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Comprehensive model metadata for each provider
# Based on popular models from HuggingFace and OpenRouter
PROVIDER_METADATA = {
    "openai": {
        "gpt-4o": {
            "name": "OpenAI: GPT-4o",
            "description": "OpenAI's most capable multimodal model. Fast, intelligent, flexible across text, vision, and audio.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4o-mini": {
            "name": "OpenAI: GPT-4o Mini",
            "description": "Fast and affordable small model for focused tasks. Great for straightforward work.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-4-turbo": {
            "name": "OpenAI: GPT-4 Turbo",
            "description": "High-intelligence model for complex tasks. Improved performance and lower cost than GPT-4.",
            "avatar": "./models/openai/default.png"
        },
        "o1": {
            "name": "OpenAI: O1",
            "description": "OpenAI's reasoning model with advanced problem-solving capabilities. Uses chain-of-thought reasoning.",
            "avatar": "./models/openai/default.png"
        },
        "o1-mini": {
            "name": "OpenAI: O1 Mini",
            "description": "Faster reasoning model for math, science, and coding tasks. Balanced speed and intelligence.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-3.5-turbo": {
            "name": "OpenAI: GPT-3.5 Turbo",
            "description": "Legacy model, fast and efficient for general tasks. Being superseded by GPT-4o.",
            "avatar": "./models/openai/default.png"
        }
    },
    
    "anthropic": {
        "claude-sonnet-4": {
            "name": "Anthropic: Claude Sonnet 4",
            "description": "Anthropic's latest Claude model. Strong reasoning, coding, and analysis capabilities.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3-5-sonnet": {
            "name": "Anthropic: Claude 3.5 Sonnet",
            "description": "Balanced model with excellent performance across most tasks. Popular for coding and analysis.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3-5-haiku": {
            "name": "Anthropic: Claude 3.5 Haiku",
            "description": "Fastest Claude model for near-instant responses. Great for quick tasks and high-volume usage.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-3-opus": {
            "name": "Anthropic: Claude 3 Opus",
            "description": "Most capable Claude model for highly complex tasks. Superior reasoning and nuance.",
            "avatar": "./models/anthropic/default.png"
        },
        "claude-instant": {
            "name": "Anthropic: Claude Instant",
            "description": "Legacy fast model for quick responses. Being superseded by Claude 3.5 Haiku.",
            "avatar": "./models/anthropic/default.png"
        }
    },
    
    "google": {
        "gemini-2.0-flash": {
            "name": "Google: Gemini 2.0 Flash",
            "description": "Google's latest fast multimodal model. Excellent for real-time applications and multimodal tasks.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-1.5-pro": {
            "name": "Google: Gemini 1.5 Pro",
            "description": "Google's most capable model with 1M+ token context. Strong at reasoning and long documents.",
            "avatar": "./models/google/gemini.png"
        },
        "gemini-1.5-flash": {
            "name": "Google: Gemini 1.5 Flash",
            "description": "Fast and efficient model for a wide range of tasks. Good balance of capability and speed.",
            "avatar": "./models/google/gemini.png"
        },
        "gemma-2-27b-it": {
            "name": "Google: Gemma 2 27B Instruct",
            "description": "Google's open model family. Strong performance for its size, good for research and deployment.",
            "avatar": "./models/google/default.png"
        },
        "gemma-2-9b-it": {
            "name": "Google: Gemma 2 9B Instruct",
            "description": "Smaller Gemma model, efficient for edge deployment and resource-constrained environments.",
            "avatar": "./models/google/default.png"
        }
    },
    
    "meta": {
        "llama-3.1-405b-instruct": {
            "name": "Meta: Llama 3.1 405B Instruct",
            "description": "Meta's largest open model. Competitive with proprietary models, strong reasoning capabilities.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3.1-70b-instruct": {
            "name": "Meta: Llama 3.1 70B Instruct",
            "description": "Large open model with strong performance across tasks. Popular for research and production.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3.1-8b-instruct": {
            "name": "Meta: Llama 3.1 8B Instruct",
            "description": "Efficient small model, great for deployment and fine-tuning. Good balance of capability and size.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3-70b-instruct": {
            "name": "Meta: Llama 3 70B Instruct",
            "description": "Previous generation Llama model. Still widely used and well-supported.",
            "avatar": "./models/meta/default.png"
        },
        "llama-3-8b-instruct": {
            "name": "Meta: Llama 3 8B Instruct",
            "description": "Previous generation small model. Efficient and reliable for many tasks.",
            "avatar": "./models/meta/default.png"
        }
    },
    
    "deepseek": {
        "deepseek-chat": {
            "name": "DeepSeek: DeepSeek Chat",
            "description": "DeepSeek's general chat model. Strong at coding, reasoning, and multilingual tasks.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-coder": {
            "name": "DeepSeek: DeepSeek Coder",
            "description": "Specialized code generation model. Excels at programming tasks across multiple languages.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-reasoner": {
            "name": "DeepSeek: DeepSeek Reasoner",
            "description": "Advanced reasoning model with enhanced logical thinking capabilities.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-v3": {
            "name": "DeepSeek: DeepSeek V3",
            "description": "Latest DeepSeek model with improved performance and efficiency.",
            "avatar": "./models/deepseek/default.png"
        },
        "deepseek-math": {
            "name": "DeepSeek: DeepSeek Math",
            "description": "Specialized for mathematical reasoning and problem-solving tasks.",
            "avatar": "./models/deepseek/default.png"
        }
    },
    
    "mistralai": {
        "mistral-large-latest": {
            "name": "Mistral: Mistral Large",
            "description": "Mistral's flagship model. Excellent at reasoning, code, and multilingual tasks.",
            "avatar": "./models/mistralai/default.png"
        },
        "mistral-small-latest": {
            "name": "Mistral: Mistral Small",
            "description": "Efficient model for classification, summarization, and targeted tasks.",
            "avatar": "./models/mistralai/default.png"
        },
        "codestral-latest": {
            "name": "Mistral: Codestral",
            "description": "Specialized for code generation and completion tasks across multiple languages.",
            "avatar": "./models/mistralai/default.png"
        },
        "open-mistral-7b": {
            "name": "Mistral: Mistral 7B",
            "description": "Open model with strong performance. Popular for research and fine-tuning.",
            "avatar": "./models/mistralai/default.png"
        },
        "mixtral-8x7b-instruct": {
            "name": "Mistral: Mixtral 8x7B Instruct",
            "description": "Mixture of experts model. Good performance with efficient inference.",
            "avatar": "./models/mistralai/default.png"
        }
    },
    
    "microsoft": {
        "phi-4": {
            "name": "Microsoft: Phi-4",
            "description": "Small, efficient model with strong reasoning capabilities. Great for edge deployment.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-3.5-mini-instruct": {
            "name": "Microsoft: Phi-3.5 Mini Instruct",
            "description": "Compact instruction-tuned model. Fast and capable for its size.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-3-mini-4k-instruct": {
            "name": "Microsoft: Phi-3 Mini 4K Instruct",
            "description": "Previous generation Phi model. Efficient and well-tested.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-3-small-8k-instruct": {
            "name": "Microsoft: Phi-3 Small 8K Instruct",
            "description": "Small Phi model with extended context window.",
            "avatar": "./models/microsoft/default.png"
        },
        "phi-3-medium-4k-instruct": {
            "name": "Microsoft: Phi-3 Medium 4K Instruct",
            "description": "Medium-sized Phi model, balanced capability and efficiency.",
            "avatar": "./models/microsoft/default.png"
        }
    },
    
    "nousresearch": {
        "hermes-3-llama-3.1-405b": {
            "name": "Nous Research: Hermes 3 405B",
            "description": "Large instruction-tuned model with strong reasoning and creative capabilities.",
            "avatar": "./models/nousresearch/default.png"
        },
        "hermes-3-llama-3.1-70b": {
            "name": "Nous Research: Hermes 3 70B",
            "description": "Balanced model for general-purpose tasks with good instruction following.",
            "avatar": "./models/nousresearch/default.png"
        },
        "hermes-2-pro-llama-3-8b": {
            "name": "Nous Research: Hermes 2 Pro 8B",
            "description": "Popular fine-tuned model, good for chat and instruction following.",
            "avatar": "./models/nousresearch/default.png"
        },
        "nous-hermes-2-mixtral-8x7b-dpo": {
            "name": "Nous Research: Hermes 2 Mixtral DPO",
            "description": "Direct preference optimized Mixtral model. Good alignment and performance.",
            "avatar": "./models/nousresearch/default.png"
        },
        "nous-hermes-llama-2-13b": {
            "name": "Nous Research: Hermes Llama 2 13B",
            "description": "Legacy Hermes model based on Llama 2. Still used in some applications.",
            "avatar": "./models/nousresearch/default.png"
        }
    },
    
    "qwen": {
        "qwen2.5-72b-instruct": {
            "name": "Qwen: Qwen2.5 72B Instruct",
            "description": "Alibaba's largest Qwen model. Strong performance across tasks, especially multilingual.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen2.5-32b-instruct": {
            "name": "Qwen: Qwen2.5 32B Instruct",
            "description": "Large Qwen model with good balance of capability and efficiency.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen2.5-7b-instruct": {
            "name": "Qwen: Qwen2.5 7B Instruct",
            "description": "Efficient Qwen model, good for deployment and fine-tuning tasks.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen2-vl-7b-instruct": {
            "name": "Qwen: Qwen2 VL 7B Instruct",
            "description": "Vision-language model from Qwen. Good for multimodal tasks.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen-max": {
            "name": "Qwen: Qwen Max",
            "description": "Alibaba's premium Qwen model via API. Highest capability in Qwen family.",
            "avatar": "./models/qwen/default.png"
        }
    },
    
    "z-ai": {
        "glm-4-plus": {
            "name": "Z.ai: GLM-4 Plus",
            "description": "Z.ai's enhanced model with improved reasoning and multilingual capabilities.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4-air": {
            "name": "Z.ai: GLM-4 Air",
            "description": "Lightweight model for fast inference and cost-effective deployment.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4": {
            "name": "Z.ai: GLM-4",
            "description": "Base GLM-4 model with strong general capabilities.",
            "avatar": "./models/z-ai/default.png"
        },
        "glm-4v": {
            "name": "Z.ai: GLM-4V",
            "description": "Vision-language variant of GLM-4. Good for multimodal tasks.",
            "avatar": "./models/z-ai/default.png"
        },
        "chatglm3-6b": {
            "name": "Z.ai: ChatGLM3 6B",
            "description": "Previous generation ChatGLM model. Still widely used.",
            "avatar": "./models/z-ai/default.png"
        }
    },
    
    "liquidai": {
        "lfm-7b": {
            "name": "Liquid AI: LFM 7B",
            "description": "Efficient language model from Liquid AI. Good balance of size and capability.",
            "avatar": "./models/liquidai/default.png"
        },
        "lfm-3b": {
            "name": "Liquid AI: LFM 3B",
            "description": "Smallest Liquid model, designed for edge deployment and resource-constrained environments.",
            "avatar": "./models/liquidai/default.png"
        },
        "lfm-40b": {
            "name": "Liquid AI: LFM 40B",
            "description": "Large Liquid model with strong performance for complex tasks.",
            "avatar": "./models/liquidai/default.png"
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
        },
        "abab6-chat": {
            "name": "MiniMax: Abab 6 Chat",
            "description": "Previous generation MiniMax chat model.",
            "avatar": "./models/minimax/default.png"
        }
    },
    
    "xiaomi-mimo": {
        "mimo-7b-chat": {
            "name": "Xiaomi: MiMo 7B Chat",
            "description": "Xiaomi's chat-optimized model for conversational tasks.",
            "avatar": "./models/xiaomi-mimo/default.png"
        },
        "mimo-7b-base": {
            "name": "Xiaomi: MiMo 7B Base",
            "description": "Base MiMo model for fine-tuning and research.",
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
        },
        "step-1-8k": {
            "name": "StepFun: Step-1 8K",
            "description": "Standard context StepFun model.",
            "avatar": "./models/stepfun/default.png"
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
            "description": "Smallest Granite model, designed for resource-constrained environments.",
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
        },
        "olmo-1-7b": {
            "name": "AllenAI: OLMo 1 7B",
            "description": "Previous generation OLMo model with full transparency.",
            "avatar": "./models/allenai/default.png"
        }
    },
    
    # Additional providers with minimal but useful metadata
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
        },
        "minicpm-s": {
            "name": "OpenBMB: MiniCPM-S",
            "description": "Small MiniCPM model for efficient deployment.",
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
