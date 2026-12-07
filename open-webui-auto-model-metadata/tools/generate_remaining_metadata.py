#!/usr/bin/env python3
"""Generate minimal metadata.json files for remaining providers.

This script creates basic metadata.json files for providers that don't have
comprehensive model lists yet. It's an authoring-time helper.
"""

import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

# Define minimal metadata for remaining providers
REMAINING_PROVIDERS = {
    "accio-lab": "Accio Lab",
    "ai21": "AI21 Labs",
    "apodex": "Apodex",
    "crownelius": "Crownelius",
    "deepreinforce": "Deep Reinforce",
    "inclusionai": "Inclusion AI",
    "jackrong": "Jackrong",
    "jinaai": "Jina AI",
    "kwaipilot": "Kwaipilot",
    "lg-ai": "LG AI",
    "nex-agi": "Nex AGI",
    "nvidia": "NVIDIA",
    "openbmb": "OpenBMB",
    "open-r1": "Open-R1",
    "ornith-ai": "Ornith AI",
    "peculiar-ragdoll": "Peculiar Ragdoll",
    "poolside": "Poolside",
    "reflection": "Reflection",
    "rekaai": "Reka AI",
    "ricursiveai": "Ricursive AI",
    "shisaai": "Shisa AI",
    "tesslate": "Tesslate",
    "thinkingmachines": "Thinking Machines",
    "xhtoken": "XHToken",
    "yuxinlu1": "Yuxinlu",
}

def create_minimal_metadata(provider: str, display_name: str):
    """Create a minimal metadata.json for a provider."""
    metadata_path = MODELS_DIR / provider / "metadata.json"
    
    # Skip if already exists
    if metadata_path.exists():
        print(f"skip  {provider}/metadata.json: already exists")
        return False
    
    # Create a basic entry with a generic model
    # The actual model IDs will depend on what's configured in the instance
    models = {
        "default": {
            "name": f"{display_name}: Default Model",
            "description": f"{display_name} model. Update metadata.json with specific model details.",
            "avatar": f"./models/{provider}/default.png"
        }
    }
    
    # Create directory if needed
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    
    # Write metadata.json
    with open(metadata_path, 'w', encoding='utf-8') as f:
        json.dump(models, f, indent=2, ensure_ascii=False)
        f.write('\n')
    
    print(f"create {provider}/metadata.json")
    return True

def main():
    """Generate metadata.json files for remaining providers."""
    created = 0
    skipped = 0
    
    for provider, display_name in REMAINING_PROVIDERS.items():
        if create_minimal_metadata(provider, display_name):
            created += 1
        else:
            skipped += 1
    
    print(f"\nDone: {created} created, {skipped} skipped")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
