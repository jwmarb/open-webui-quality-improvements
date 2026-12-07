#!/usr/bin/env python3
"""Add models from Artificial Analysis leaderboards page.

Comprehensive list of models from https://artificialanalysis.ai/leaderboards/models
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Models from Artificial Analysis leaderboards
LEADERBOARD_MODELS = {
    "deepseek": {
        "deepseek-v4-pro-0813-max": {
            "name": "DeepSeek: DeepSeek V4 Pro 0813 Max",
            "description": "DeepSeek's high-performance model with 1M context window. Strong reasoning capabilities.",
            "avatar": "./models/deepseek/default.png"
        }
    },
    
    "nanbeige": {
        "nanbeige4.3-33b": {
            "name": "Nanbeige: Nanbeige4.3-33B",
            "description": "Nanbeige's 33B parameter model with 524k context window.",
            "avatar": "./models/nanbeige/default.png"
        }
    },
    
    "thinkingmachines": {
        "inkling-2-mini": {
            "name": "Thinking Machines: Inkling 2 Mini",
            "description": "Thinking Machines' Inkling 2 Mini model with 1M context window.",
            "avatar": "./models/thinkingmachines/default.png"
        },
        "inkling-xhigh": {
            "name": "Thinking Machines: Inkling XHigh",
            "description": "High-performance Inkling model from Thinking Machines.",
            "avatar": "./models/thinkingmachines/default.png"
        }
    },
    
    "china-mobile": {
        "jt-4.1-flash-236b-a21b": {
            "name": "China Mobile: JT-4.1 Flash 236B A21B",
            "description": "China Mobile's JT-4.1 Flash model with 262k context window.",
            "avatar": "./models/china-mobile/default.png"
        }
    },
    
    "ifm": {
        "k2-horizon-375b-a23b": {
            "name": "IFM: K2 Horizon 375B A23B",
            "description": "Cost-effective model with $0.00 per million tokens. 524k context window.",
            "avatar": "./models/ifm/default.png"
        },
        "k2-horizon-32b": {
            "name": "IFM: K2 Horizon 32B",
            "description": "K2 Horizon 32B model with 524k context window.",
            "avatar": "./models/ifm/default.png"
        },
        "k2-horizon-mova-36b-a4b": {
            "name": "IFM: K2 Horizon MoVA 36B A4B",
            "description": "K2 Horizon MoVA variant with 524k context window.",
            "avatar": "./models/ifm/default.png"
        },
        "k2-horizon-7b": {
            "name": "IFM: K2 Horizon 7B",
            "description": "K2 Horizon 7B model with 524k context window.",
            "avatar": "./models/ifm/default.png"
        },
        "k2-horizon-3.7b": {
            "name": "IFM: K2 Horizon 3.7B",
            "description": "Small K2 Horizon model for resource-constrained environments.",
            "avatar": "./models/ifm/default.png"
        }
    },
    
    "reflection": {
        "beam-1.0": {
            "name": "Reflection: Beam 1.0",
            "description": "Reflection's Beam 1.0 model with 1M context window. Cost-effective at $0.28 per million tokens.",
            "avatar": "./models/reflection/default.png"
        }
    },
    
    "upstage": {
        "solar-pro-4": {
            "name": "Upstage: Solar Pro 4",
            "description": "Upstage's Solar Pro 4 model with 512k context window.",
            "avatar": "./models/upstage/default.png"
        }
    },
    
    "apodex": {
        "apodex-1.1": {
            "name": "Apodex: Apodex 1.1",
            "description": "Apodex 1.1 model with 256k context window.",
            "avatar": "./models/apodex/default.png"
        }
    },
    
    "nvidia": {
        "nemotron-3.5-super-vl": {
            "name": "NVIDIA: Nemotron 3.5 Super VL",
            "description": "NVIDIA's Nemotron 3.5 Super vision-language model with 1M context window.",
            "avatar": "./models/nvidia/default.png"
        },
        "nemotron-3-ultra-550b-a55b": {
            "name": "NVIDIA: Nemotron 3 Ultra 550B A55B",
            "description": "NVIDIA's Nemotron 3 Ultra model with 262k context window.",
            "avatar": "./models/nvidia/default.png"
        },
        "nemotron-3.5-lightning": {
            "name": "NVIDIA: Nemotron 3.5 Lightning",
            "description": "NVIDIA's Nemotron 3.5 Lightning model for fast inference.",
            "avatar": "./models/nvidia/default.png"
        }
    },
    
    "google": {
        "gemini-3.5-flash-lite": {
            "name": "Google: Gemini 3.5 Flash-Lite",
            "description": "Google's Gemini 3.5 Flash-Lite model with 1M context window. Fast and efficient.",
            "avatar": "./models/google/gemini.png"
        },
        "gemma-4-31b": {
            "name": "Google: Gemma 4 31B",
            "description": "Google's Gemma 4 31B model. Strong performance for its size.",
            "avatar": "./models/google/default.png"
        },
        "gemma-4-26b-a4b": {
            "name": "Google: Gemma 4 26B A4B",
            "description": "Google's Gemma 4 26B A4B model with 256k context window.",
            "avatar": "./models/google/default.png"
        }
    },
    
    "openbmb": {
        "minicpm5-15b-a2.5b": {
            "name": "OpenBMB: MiniCPM5-15B-A2.5B",
            "description": "OpenBMB's MiniCPM5 model with $0.00 per million tokens. Cost-effective.",
            "avatar": "./models/openbmb/default.png"
        }
    },
    
    "korea-telecom": {
        "midm-k-3.0-pro": {
            "name": "Korea Telecom: Mi:dm K 3.0 Pro",
            "description": "Korea Telecom's Mi:dm K 3.0 Pro model with 262k context window.",
            "avatar": "./models/korea-telecom/default.png"
        }
    },
    
    "sk-telecom": {
        "a-x-k2": {
            "name": "SK Telecom: A.X-K2",
            "description": "SK Telecom's A.X-K2 model with 262k context window.",
            "avatar": "./models/sk-telecom/default.png"
        }
    },
    
    "ibm": {
        "granite-4.2-3b": {
            "name": "IBM: Granite 4.2 3B",
            "description": "IBM's Granite 4.2 3B model with 131k context window.",
            "avatar": "./models/ibm/default.png"
        },
        "granite-4.0": {
            "name": "IBM: Granite 4.0",
            "description": "IBM's Granite 4.0 model with 256k context window.",
            "avatar": "./models/ibm/default.png"
        }
    },
    
    "meta": {
        "muse-glimmer-high": {
            "name": "Meta: Muse Glimmer High",
            "description": "Meta's Muse Glimmer High model with 131k context window.",
            "avatar": "./models/meta/default.png"
        }
    },
    
    "liquidai": {
        "lfm3-1.7b": {
            "name": "Liquid AI: LFM3-1.7B",
            "description": "Liquid AI's LFM3-1.7B model with 262k context window. Cost-effective at $0.17 per million tokens.",
            "avatar": "./models/liquidai/default.png"
        }
    },
    
    "qwen": {
        "qwen3.5-omni-plus": {
            "name": "Qwen: Qwen3.5 Omni Plus",
            "description": "Qwen's Qwen3.5 Omni Plus model with 256k context window.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen3.5-122b-a10b": {
            "name": "Qwen: Qwen3.5 122B A10B",
            "description": "Qwen's Qwen3.5 122B A10B model with 262k context window.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen3.5-397b-a17b": {
            "name": "Qwen: Qwen3.5 397B A17B",
            "description": "Qwen's Qwen3.5 397B A17B model with 262k context window.",
            "avatar": "./models/qwen/default.png"
        },
        "qwen3.5-9b": {
            "name": "Qwen: Qwen3.5 9B",
            "description": "Qwen's Qwen3.5 9B model with 131k context window.",
            "avatar": "./models/qwen/default.png"
        }
    },
    
    "amazon": {
        "nova-2.0-pro": {
            "name": "Amazon: Nova 2.0 Pro",
            "description": "Amazon's Nova 2.0 Pro model with 256k context window.",
            "avatar": "./models/amazon/default.png"
        }
    },
    
    "openai": {
        "gpt-oss-120b": {
            "name": "OpenAI: GPT-OSS 120B",
            "description": "OpenAI's GPT-OSS 120B model with 131k context window.",
            "avatar": "./models/openai/default.png"
        },
        "o3": {
            "name": "OpenAI: O3",
            "description": "OpenAI's O3 reasoning model with 200k context window.",
            "avatar": "./models/openai/default.png"
        },
        "gpt-oss-20b": {
            "name": "OpenAI: GPT-OSS 20B",
            "description": "OpenAI's GPT-OSS 20B model with 131k context window.",
            "avatar": "./models/openai/default.png"
        }
    },
    
    "google": {
        "gemma-3-270m": {
            "name": "Google: Gemma 3 270M",
            "description": "Google's smallest Gemma model with 32k context window.",
            "avatar": "./models/google/default.png"
        }
    }
}

def create_missing_provider_dirs():
    """Create directories for providers that don't exist yet."""
    for provider in LEADERBOARD_MODELS.keys():
        provider_dir = MODELS_DIR / provider
        if not provider_dir.exists():
            provider_dir.mkdir(parents=True, exist_ok=True)
            # Create a placeholder avatar
            avatar_path = provider_dir / "default.png"
            if not avatar_path.exists():
                try:
                    from PIL import Image
                    img = Image.new('RGBA', (200, 200), (100, 100, 100, 255))
                    img.save(avatar_path, 'PNG')
                except ImportError:
                    # If PIL is not available, create a minimal PNG file
                    import struct
                    import zlib
                    # Minimal 1x1 PNG
                    png_data = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82'
                    avatar_path.write_bytes(png_data)
            print(f"Created provider directory: {provider}")

def update_metadata():
    """Update metadata.json files with leaderboard models."""
    updated = 0
    
    for provider, models in LEADERBOARD_MODELS.items():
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
        
        print(f"update {provider}/metadata.json: added {len(models)} models from leaderboards")
        updated += 1
    
    print(f"\nDone: updated {updated} providers with leaderboard models")
    return 0

if __name__ == "__main__":
    create_missing_provider_dirs()
    raise SystemExit(update_metadata())
