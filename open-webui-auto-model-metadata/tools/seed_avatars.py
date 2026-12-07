#!/usr/bin/env python3
"""Authoring-time helper: seed skill/models/ avatars from the curated folder.

This script is NOT shipped and NOT imported at run time — it needs Pillow,
which the stdlib-only rule excludes from install.py and tool.py. Rasterizing
once at authoring time is the same split the repo's ADR-0001 makes for the
installers: authoring toolchains may use Pillow; shipped scripts may not.

Usage (from the repository root or anywhere):

    ~/.conda/envs/open-webui/bin/python tools/seed_avatars.py \
        --source ~/Nextcloud/"Model Providers"

Copies (converting WEBP -> PNG so every checked-in avatar is a PNG, matching
the spec's folder layout) into skill/models/<family>/:

    Qwen.webp     -> qwen/default.png
    Google.webp   -> google/default.png
    Gemini.png    -> google/gemini.png      (family-specific)
    Meta.png      -> meta/default.png
    Anthropic.png -> anthropic/default.png

Existing files are never overwritten unless --force is given: the library is
hand-curated, and a re-seed must not clobber an operator's edits.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "skill" / "models"

#: (source file in the curated folder, destination under skill/models/)
SEEDS = [
    # Major providers
    ("Qwen.webp", "qwen/default.png"),
    ("Google.webp", "google/default.png"),
    ("Gemini.png", "google/gemini.png"),  # family-specific
    ("Meta.png", "meta/default.png"),
    ("Anthropic.png", "anthropic/default.png"),
    ("OpenAI.webp", "openai/default.png"),
    ("Mistral.png", "mistralai/default.png"),
    ("DeepSeek.png", "deepseek/default.png"),
    
    # Additional providers
    ("Accio-Lab.webp", "accio-lab/default.png"),
    ("AI21.jpg", "ai21/default.png"),
    ("AllenAI.png", "allenai/default.png"),
    ("Apodex.webp", "apodex/default.png"),
    ("Crownelius.webp", "crownelius/default.png"),
    ("DeepReinforce.webp", "deepreinforce/default.png"),
    ("IBM.webp", "ibm/default.png"),
    ("inclusionAI.webp", "inclusionai/default.png"),
    ("Jackrong.webp", "jackrong/default.png"),
    ("JinaAI.png", "jinaai/default.png"),
    ("Kwaipilot.webp", "kwaipilot/default.png"),
    ("LG AI.webp", "lg-ai/default.png"),
    ("LiquidAI.webp", "liquidai/default.png"),
    ("Microsoft.webp", "microsoft/default.png"),
    ("MiniMax.webp", "minimax/default.png"),
    ("Nex-AGI.webp", "nex-agi/default.png"),
    ("NousResearch.png", "nousresearch/default.png"),
    ("NVIDIA.jpg", "nvidia/default.png"),
    ("OpenBMB.webp", "openbmb/default.png"),
    ("Open-R1.webp", "open-r1/default.png"),
    ("ornith-ai.webp", "ornith-ai/default.png"),
    ("peculiar-ragdoll.webp", "peculiar-ragdoll/default.png"),
    ("poolside.webp", "poolside/default.png"),
    ("Reflection.webp", "reflection/default.png"),
    ("RekaAI.webp", "rekaai/default.png"),
    ("RicursiveAI.webp", "ricursiveai/default.png"),
    ("ShisaAI.webp", "shisaai/default.png"),
    ("StepFun.png", "stepfun/default.png"),
    ("Tesslate.webp", "tesslate/default.png"),
    ("ThinkingMachines.webp", "thinkingmachines/default.png"),
    ("xhtoken.webp", "xhtoken/default.png"),
    ("xiaomi-mimo.webp", "xiaomi-mimo/default.png"),
    ("yuxinlu1.webp", "yuxinlu1/default.png"),
    ("Z.ai.png", "z-ai/default.png"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, help="the curated avatar folder")
    parser.add_argument("--force", action="store_true", help="overwrite existing avatars")
    args = parser.parse_args()

    try:
        from PIL import Image
    except ImportError:
        print("error: Pillow is required (authoring-time only). Use the Open WebUI "
              "environment, e.g. ~/.conda/envs/open-webui/bin/python", file=sys.stderr)
        return 2

    source = pathlib.Path(args.source).expanduser()
    if not source.is_dir():
        print(f"error: {source} is not a directory", file=sys.stderr)
        return 2

    rc = 0
    for src_name, dst_rel in SEEDS:
        src = source / src_name
        dst = MODELS_DIR / dst_rel
        if not src.is_file():
            print(f"skip   {dst_rel}: {src} does not exist")
            continue
        if dst.exists() and not args.force:
            print(f"keep   {dst_rel}: already exists (--force to overwrite)")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        im = Image.open(src)
        if dst.suffix == ".png" and im.format != "PNG":
            im = im.convert("RGBA")
            im.save(dst, "PNG", optimize=True)
        else:
            im.save(dst)
        print(f"seeded {dst_rel} from {src_name} ({im.format}, {im.size[0]}x{im.size[1]})")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
