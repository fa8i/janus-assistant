#!/usr/bin/env bash
# Entrypoint used by systemd (janus-runtime / agentify-runtime units) and for
# manual runs from a checkout. Installs the package (editable) unless skipped,
# then starts the Telegram bridge (when configured) and the JANUS runtime.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${RUNTIME_ROOT}/../.." && pwd)"

HOST="${AGENT_RUNTIME_HOST:-127.0.0.1}"
PORT="${AGENT_RUNTIME_PORT:-8787}"

if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: python3 not found." >&2
  exit 1
fi

if [[ "${AGENT_RUNTIME_SKIP_PIP_INSTALL:-false}" != "true" ]]; then
  "${PYTHON_BIN}" -m pip install -q -e "${REPO_ROOT}[telegram]"
fi

# Start the Telegram bridge only when it is enabled and a bot token is available
# (either exported in the environment or present in the repo .env).
telegram_token_configured() {
  if [[ -n "${TELEGRAM_BOT_TOKEN:-}" || -n "${TELEGRAM_API_KEY:-}" ]]; then
    return 0
  fi
  if [[ -f "${REPO_ROOT}/.env" ]]; then
    local value
    value="$(grep -E '^[[:space:]]*(TELEGRAM_BOT_TOKEN|TELEGRAM_API_KEY)[[:space:]]*=' "${REPO_ROOT}/.env" \
      | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'"'")"
    [[ -n "${value}" ]] && return 0
  fi
  return 1
}

if [[ "${AGENT_TELEGRAM_ENABLED:-true}" != "false" ]] && telegram_token_configured; then
  echo "Starting JANUS Telegram bridge..."
  (cd "${REPO_ROOT}" && "${PYTHON_BIN}" -m janus.telegram) &
  BOT_PID=$!
  trap 'echo "Stopping Telegram bridge..."; kill $BOT_PID 2>/dev/null' EXIT INT TERM
else
  echo "Telegram bridge disabled or not configured; starting runtime only."
fi

cd "${REPO_ROOT}"
exec_uvicorn() {
  "${PYTHON_BIN}" -m uvicorn janus.runtime.main:app --host "${HOST}" --port "${PORT}" --no-access-log
}
exec_uvicorn
