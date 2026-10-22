#!/usr/bin/env bash
# Verification for Open WebUI Blackhole.
#
#   ./run_tests.sh    # offline suites (no server, no model): full pytest + mypy on the plugins
#
set -uo pipefail
cd "$(dirname "$0")"
if [[ -z "${PYTHON:-}" ]]; then
  if [[ -x "$HOME/.conda/envs/owui/bin/python" ]]; then PYTHON="$HOME/.conda/envs/owui/bin/python"; else PYTHON=python3; fi
fi
status=0
run() { echo; echo "=== $*"; "$@" || status=1; }

run "$PYTHON" -m compileall -q filter.py tool.py action.py event.py install.py tests
run "$PYTHON" -m pytest
run bash -c "cd open_webui_blackhole && \"$PYTHON\" -m mypy open_webui_blackhole"
run bash -c "cd open_webui_blackhole && \"$PYTHON\" -m mypy --config-file pyproject.toml ../filter.py ../tool.py ../action.py ../event.py"

echo
[[ $status -eq 0 ]] && echo "all suites passed" || echo "FAILURES above"
exit $status
