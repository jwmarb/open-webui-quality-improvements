#!/usr/bin/env bash
set -euo pipefail

# Run the thinking-slider test suite.
# Uses the Open WebUI conda env's Python when available; honours PYTHON= override.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -n "${PYTHON:-}" ]]; then
    PY="$PYTHON"
elif [[ -x "$HOME/.conda/envs/owui/bin/python" ]]; then
    PY="$HOME/.conda/envs/owui/bin/python"
elif [[ -x "$HOME/.conda/envs/open-webui/bin/python" ]]; then
    PY="$HOME/.conda/envs/open-webui/bin/python"
else
    PY="python3"
fi

echo "Using Python: $PY"
exec "$PY" -m pytest "$SCRIPT_DIR/tests/" -v "$@"
