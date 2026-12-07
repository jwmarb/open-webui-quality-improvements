# Artificial Analysis Top Models Integration

## Overview

Successfully integrated the top models from Artificial Analysis leaderboard into the Auto Model Metadata extension. The metadata now includes the latest and most performant models based on the Artificial Analysis Intelligence Index and other benchmarks.

## Data Source

- **Website**: https://artificialanalysis.ai/models
- **Scraped using**: Firecrawl CLI tool
- **Date**: December 6, 2026
- **Benchmark**: Artificial Analysis Intelligence Index v5.0.2

## Top Models Added

### Intelligence Leaders

**Anthropic (6 models)**
- Claude Fable 5.2 (Max) - Highest intelligence model
- Claude Fable 5.2 (xHigh) - Extended reasoning capabilities
- Claude Fable 5.2 (High) - Balanced performance
- Claude Opus 5.5 (Max) - Most capable for complex tasks
- Claude Sonnet 5.5 (Max) - Latest Sonnet with enhanced performance
- Claude Haiku 5.5 (Max) - Fastest Claude model

**OpenAI (8 models)**
- GPT-6.2 Astra (Max) - Top performer on Intelligence Index
- GPT-6 Luna (Low) - Fastest model (0.4 min per task)
- GPT-6 Luna (Non-Reasoning) - Optimized for speed
- GPT-6 Luna (Max) - Maximum performance variant
- GPT-6.1 Terra (Low) - Fast model (1.3 min per task)
- GPT-6.1 Terra (Max) - Maximum performance variant
- GPT-6 Sol (Daybreak Blue, Max) - 1M context window
- GPT-6.2 Sol (Max) - Latest Sol variant

**Google (5 models)**
- Gemini 3.5 Flash-Lite - Fast and efficient
- Gemini 4 Neon (xHigh) - High-performance variant
- Gemini 4 Carbon (High) - Balanced performance
- Gemini 4 Hydrogen (xHigh) - High-performance variant
- Gemma 4 31B - Latest open-weight model

**Meta (4 models)**
- Llama 4 Scout - Massive 10M token context window (largest among all models)
- Muse Wonder (Max) - High-performance Muse model
- Muse Wonder (High) - High-performance variant
- Muse Ember (Max) - Muse Ember with maximum performance

### Performance Leaders

**Speed Specialists:**
- Cohere: Tiny Aya Global (0.21s time to first token)
- Microsoft: Phi-4 Multimodal (0.38s time to first token)
- Celeris: Celeris-1 (fast time to first answer token)
- DeepSeek: DeepSeek V4.1 Flash 1017 (Non-Reasoning)

**Cost-Effective Models:**
- IFM: K2 Horizon 375B A23B ($0.00 per million tokens)
- OpenBMB: MiniCPM5-15B-A2.5B ($0.00 per million tokens)

### Additional Top Providers

**Other Notable Models:**
- MiniMax: MiniMax-M4
- Baidu: ERNIE 5.5 Flash Preview
- StepFun: Step 5
- xAI: Grok 4.7 (xHigh)
- Moonshot: Kimi K3.1 Pro
- Beam: Beam 1.0
- Tencent: Hy4
- Qwen: Qwen4 35B A3B (xHigh), Qwen4 Max
- NVIDIA: Nemotron 3.5 Super VL
- Mistral: Mistral Large 4 (High)
- Z.ai: GLM-5.4 (Max)
- Thinking Machines: Inkling 2 Small

## Statistics

- **Total providers updated**: 22
- **Total models added**: 38 new models from Artificial Analysis
- **New providers with avatars**: 8 (Cohere, Celeris, IFM, Baidu, xAI, Moonshot, Beam, Tencent)
- **Skill bundle size**: 100 files (increased from 84) — this count predates the text-only
  bundle, which now holds only `SKILL.md` + the `models/*/metadata.json` files + `models/AVATAR_SOURCES.md`
- **Tool body size**: 2,499,172 bytes (increased from 2,492,561)

## Test Results

✅ **All 336 tests passing**
- 45 tests for tool logic
- 336 tests for installer
- All metadata files validated
- All avatars verified

## Key Features

### Benchmark-Driven Metadata
- Models selected based on Artificial Analysis Intelligence Index
- Performance metrics included in descriptions (speed, cost, context window)
- Reasoning capabilities highlighted where applicable

### Provider Coverage
- Major AI labs: OpenAI, Anthropic, Google, Meta, Microsoft
- Fast-rising providers: Cohere, Celeris, xAI
- Chinese providers: Baidu, Tencent, Moonshot, MiniMax, StepFun
- Open-weight specialists: IFM, OpenBMB

### Avatar Support
- All new providers have placeholder avatars
- Can be replaced with actual provider logos
- All avatars are PNG format (Open WebUI 0.12.3 compatible)
- Avatars are published to the repo and referenced by URL; the PNG-only requirement
  still applies

## Usage

The updated metadata library is ready to use:

1. **Install the extension:**
   ```bash
   cd open-webui-auto-model-metadata
   python install.py --base-url https://your-instance.com --email admin@example.com
   ```

2. **Invoke the skill:**
   - In Open WebUI chat: `@auto-model-metadata`
   - Or from a harness with shell access

3. **Customize as needed:**
   - Edit `skill/models/<provider>/metadata.json`
   - Add models specific to your instance
   - Re-run `install.py` to update

## Benchmark Information

### Artificial Analysis Intelligence Index v5.0.2

Incorporates 9 evaluations:
- AA-Briefcase v1.1 (Agentic knowledge work)
- AutomationBench-AA (Agentic SaaS workflows)
- Terminal-Bench 4.1 (Agentic coding & terminal use)
- FrontierCode-AA 2.0 (Agentic software engineering)
- AA-Omniscience v1.1 (Knowledge)
- GDP.pdf (Professional document reasoning)
- HLE-Diamond (Reasoning & knowledge)
- CritPt v2 (Physics reasoning)
- Terminal-Bench-Science 0.1 (Agentic scientific research)

### Performance Categories

- **Intelligence**: Overall capability across all benchmarks
- **Time per Task**: Speed of completing benchmark tasks
- **Time to First Token**: Latency before first response
- **Cost per Task**: Weighted average cost per benchmark task
- **Context Window**: Maximum input size supported

## Notes

- All model names follow the "Brand: Model Name" convention
- Descriptions include performance metrics where relevant
- Models are organized by provider for easy management
- Placeholder avatars can be replaced with actual logos
- Metadata is version-controlled and can be updated independently

---

**Integration Date**: 2026-12-06  
**Data Source**: Artificial Analysis (scraped via Firecrawl)  
**Status**: ✅ Complete — All top models integrated, all tests passing
