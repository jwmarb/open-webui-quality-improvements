#!/usr/bin/env python3
"""Generate metadata.json files for all model families.

This script creates metadata.json files with common models for each provider.
It's an authoring-time helper and not shipped with the extension.
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Define common models for each provider
PROVIDER_MODELS = {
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
        "o1": {
            "name": "OpenAI: O1",
            "description": "OpenAI's reasoning model with advanced problem-solving capabilities. Uses chain-of-thought reasoning.",
            "avatar": "./models/openai/default.png"
        },
        "o1-mini": {
            "name": "OpenAI: O1 Mini",
            "description": "Faster reasoning model for math, science, and coding tasks. Balanced speed and intelligence.",
            "avatar": "./models/openai/default.png"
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
        }
    },
    # Additional providers with minimal metadata
    "ibm": {
        "granite-3.0-8b-instruct": {
            "name": "IBM: Granite 3.0 8B Instruct",
            "description": "IBM's efficient instruction-tuned model for enterprise tasks.",
            "avatar": "./models/ibm/default.png"
        }
    },
    "allenai": {
        "olmo-2-13b-instruct": {
            "name": "AllenAI: OLMo 2 13B Instruct",
            "description": "Fully open model with training data and code released. Strong research model.",
            "avatar": "./models/allenai/default.png"
        }
    },
    "liquidai": {
        "lfm-7b": {
            "name": "Liquid AI: LFM 7B",
            "description": "Efficient language model from Liquid AI. Good balance of size and capability.",
            "avatar": "./models/liquidai/default.png"
        }
    },
    "minimax": {
        "minimax-text-01": {
            "name": "MiniMax: Text-01",
            "description": "MiniMax's text model with strong multilingual capabilities.",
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
        }
    },
}

def main():
    """Generate metadata.json files for all providers."""
    created = 0
    skipped = 0
    
    for provider, models in PROVIDER_MODELS.items():
        metadata_path = MODELS_DIR / provider / "metadata.json"
        
        # Skip if already exists
        if metadata_path.exists():
            print(f"skip  {provider}/metadata.json: already exists")
            skipped += 1
            continue
        
        # Create directory if needed
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Write metadata.json
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump(models, f, indent=2, ensure_ascii=False)
            f.write('\n')
        
        print(f"create {provider}/metadata.json: {len(models)} models")
        created += 1
    
    print(f"\nDone: {created} created, {skipped} skipped")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
