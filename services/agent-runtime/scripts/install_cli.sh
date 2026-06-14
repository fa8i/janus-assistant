#!/usr/bin/env bash
# Installs the `janus` (and legacy `assistant`) commands into ~/.local/bin,
# backed by the repo virtualenv (.venv, created if missing).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
VENV_DIR="${REPO_ROOT}/.venv"
TARGET_DIR="${HOME}/.local/bin"
BASHRC_PATH="${HOME}/.bashrc"
PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  echo "Creating virtualenv at ${VENV_DIR}..."
  python3 -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/python" -m pip install -q --upgrade pip
echo "Installing janus (editable, with Telegram support)..."
"${VENV_DIR}/bin/python" -m pip install -q -e "${REPO_ROOT}[telegram]"

mkdir -p "${TARGET_DIR}"
for name in janus assistant; do
  ln -sf "${VENV_DIR}/bin/${name}" "${TARGET_DIR}/${name}"
done

echo "Installed: ${TARGET_DIR}/janus (alias: assistant)"

if [[ ":$PATH:" != *":${TARGET_DIR}:"* ]]; then
  echo "${TARGET_DIR} is not in current PATH."
  if [[ -f "${BASHRC_PATH}" ]] && ! grep -Fq "${PATH_LINE}" "${BASHRC_PATH}"; then
    echo "${PATH_LINE}" >> "${BASHRC_PATH}"
    echo "Added ${TARGET_DIR} to ${BASHRC_PATH}."
  fi
  echo "Run this once in your current shell:"
  echo "  export PATH=\"${TARGET_DIR}:\$PATH\""
fi
echo "Get started with: janus onboard"
