#!/usr/bin/env bash
# Builds a distributable wheel + sdist of janus-assistant into dist/.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3)"
fi

cd "${REPO_ROOT}"
"${PYTHON_BIN}" -m pip install -q --upgrade build
"${PYTHON_BIN}" -m build

echo
echo "Artifacts in ${REPO_ROOT}/dist:"
ls -1 "${REPO_ROOT}/dist" | tail -2
echo
echo "Install anywhere with: pip install dist/<wheel> 'janus-assistant[telegram]'"
