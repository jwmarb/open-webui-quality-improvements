#!/usr/bin/env bash
# Verification for Open WebUI Subagents.
#
#   ./run_tests.sh                 # offline suites (no server, no model): logic, runtime, filter, installer
#   ./run_tests.sh --live [MODEL]  # also the live suites against a running Open WebUI with the extension
#                                  # installed (default http://localhost:3112, see docs/dev-server.sh)
#   ./run_tests.sh --restart       # also the kill -9 / restart test (kills and restarts the dev server!)
#
# The live suites drive a real model; set OPENWEBUI_URL to point elsewhere.
set -uo pipefail
cd "$(dirname "$0")"
if [[ -z "${PYTHON:-}" ]]; then
  if [[ -x "$HOME/.conda/envs/owui/bin/python" ]]; then PYTHON="$HOME/.conda/envs/owui/bin/python"; else PYTHON=python3; fi
fi
if ! "$PYTHON" -c 'import pydantic' 2>/dev/null; then
  echo "error: $PYTHON needs pydantic (use the Open WebUI environment, e.g. PYTHON=...)" >&2
  exit 2
fi
status=0
run() { echo; echo "=== $*"; "$@" || status=1; }

run "$PYTHON" -m py_compile tool.py filter.py install.py tests/*.py
# Undefined names compile fine and only fail when the line runs. The offline suite now drives the
# real OpenWebUIEffects over tests/fx_host.py, so most of its write half executes here — but not
# every branch does, so pyflakes stays as the only check on the paths no scenario reaches. 4c09d95
# was a NameError of exactly that kind, caught by this gate rather than by a test.
if "$PYTHON" -m pyflakes --version >/dev/null 2>&1; then
  no_undefined_names() { ! "$PYTHON" -m pyflakes tool.py filter.py install.py | grep -E "undefined name|referenced before assignment"; }
  run no_undefined_names
else
  echo "note: pyflakes not installed ($PYTHON -m pip install pyflakes); skipped the undefined-name check"
fi
for suite in tests/test_tool_logic.py tests/test_tool_runtime.py tests/test_filter.py tests/test_install.py; do
  run "$PYTHON" "$suite"
done

BASE="${OPENWEBUI_URL:-http://localhost:3112}"
MODEL="${2:-qwen3.8-27b}"
if [[ "${1:-}" == "--live" || "${1:-}" == "--restart" ]]; then
  run "$PYTHON" tests/live_smoke.py --base-url "$BASE" --model "$MODEL"
  run "$PYTHON" tests/live_steering.py --base-url "$BASE" --model "$MODEL"
fi
if [[ "${1:-}" == "--restart" ]]; then
  run "$PYTHON" tests/live_restart.py "$MODEL"
fi

echo
[[ $status -eq 0 ]] && echo "all suites passed" || echo "FAILURES above"
exit $status
