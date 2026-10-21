#!/usr/bin/env bash
# Full local verification. Needs: python with playwright + chromium, and (only if
# libnspr4/libnss3 are not system libraries) LD_LIBRARY_PATH for the browser.
#
#   ./run_tests.sh              # unit + render + tool-flow suites
#   ./run_tests.sh --e2e dark   # also drive a live Open WebUI + model
set -uo pipefail
cd "$(dirname "$0")"
# The suites import tool.py, which imports fastapi — run them with the same Python
# that runs Open WebUI. Override with PYTHON=...
if [[ -z "${PYTHON:-}" ]]; then
  if [[ -x "$HOME/.conda/envs/owui/bin/python" ]]; then PYTHON="$HOME/.conda/envs/owui/bin/python"; else PYTHON=python3; fi
fi
PY="$PYTHON"
if ! "$PY" -c 'import fastapi, playwright' 2>/dev/null; then
  echo "error: $PY needs fastapi and playwright (use the Open WebUI environment, e.g. PYTHON=...)" >&2
  exit 2
fi
status=0

for suite in tests/filter_test.py tests/install_test.py tests/dom_test.py tests/tool_flow_test.py; do
  echo
  echo "=== $suite"
  "$PY" "$suite" || status=1
done

for theme in light dark; do
  echo
  echo "=== tests/render_test.py --theme $theme"
  "$PY" tests/render_test.py --theme "$theme" || status=1
done

if [[ "${1:-}" == "--e2e" ]]; then
  echo
  echo "=== tests/e2e.py (${2:-light})"
  "$PY" tests/e2e.py --theme "${2:-light}" || status=1
fi

echo
[[ $status -eq 0 ]] && echo "all suites passed" || echo "FAILURES above"
exit $status
