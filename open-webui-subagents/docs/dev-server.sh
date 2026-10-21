#!/bin/bash
export DATA_DIR=/home/joseph/open-webui-quality-improvements/open-webui-subagents/.owui-data
export OPENAI_API_BASE_URL=http://eagle.lan:8080/v1
export OPENAI_API_KEY=sk-none
export ENABLE_OLLAMA_API=false
export CUDA_VISIBLE_DEVICES=""
export WEBUI_SECRET_KEY=subagents-dev-secret
export ENABLE_SIGNUP=true
export DEFAULT_USER_ROLE=user
export ANONYMIZED_TELEMETRY=false
export SCARF_NO_ANALYTICS=true
export DO_NOT_TRACK=true
export ENABLE_VERSION_UPDATE_CHECK=false
export RATE_LIMIT_AUTH=1000/minute
export RATE_LIMIT_USER=10000/minute
export ENABLE_API_KEYS=true
exec /home/joseph/.conda/envs/owui/bin/open-webui serve --host 0.0.0.0 --port 3112
