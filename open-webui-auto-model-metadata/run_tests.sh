#!/usr/bin/env bash
# Offline tests for auto-model-metadata.
#
#   ./run_tests.sh                 # run all offline test suites
#   ./run_tests.sh --live          # (not implemented yet) live tests against a running instance
#
# The offline suites need no server: they use an in-process FakeApi and
# exercise the pure logic in tool.py and install.py.

set -uo pipefail
cd "$(dirname "$0")"

if [[ -z "${PYTHON:-}" ]]; then
  if [[ -x "$HOME/.conda/envs/owui/bin/python" ]]; then
    PYTHON="$HOME/.conda/envs/owui/bin/python"
  elif [[ -x "$HOME/.conda/envs/open-webui/bin/python" ]]; then
    PYTHON="$HOME/.conda/envs/open-webui/bin/python"
  else
    PYTHON=python3
  fi
fi

if ! "$PYTHON" -c 'import pydantic' 2>/dev/null; then
  echo "error: $PYTHON needs pydantic (use the Open WebUI environment, e.g. PYTHON=...)" >&2
  exit 2
fi

status=0
run() { echo; echo "=== $*"; "$@" || status=1; }

run "$PYTHON" -m py_compile tool.py install.py tests/*.py

# Undefined names compile fine and only fail when the line runs. The offline
# suites exercise most paths, so pyflakes is the only check on the rest.
if "$PYTHON" -m pyflakes --version >/dev/null 2>&1; then
  no_undefined_names() { ! "$PYTHON" -m pyflakes tool.py install.py | grep -E "undefined name|referenced before assignment"; }
  run no_undefined_names
else
  echo "note: pyflakes not installed ($PYTHON -m pip install pyflakes); skipped the undefined-name check"
fi

run "$PYTHON" tests/test_tool_logic.py
run "$PYTHON" tests/test_install.py

if [[ "${1:-}" == "--live" ]]; then
  echo "note: live tests not yet implemented"
fi

echo
if [[ $status -eq 0 ]]; then
  echo "All tests passed."
else
  echo "Some tests failed."
fi
exit $status
