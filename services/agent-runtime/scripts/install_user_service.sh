#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${RUNTIME_ROOT}/../.." && pwd)"
SERVICE_SRC="${RUNTIME_ROOT}/systemd/janus-runtime.service"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
SERVICE_DEST="${SYSTEMD_USER_DIR}/janus-runtime.service"

mkdir -p "${SYSTEMD_USER_DIR}"
# Render the template with the actual checkout path and drop template comments.
sed "s|{{REPO_ROOT}}|${REPO_ROOT}|g" "${SERVICE_SRC}" | grep -v '^#' > "${SERVICE_DEST}"

echo "Installed service unit at ${SERVICE_DEST} (repo root: ${REPO_ROOT})"
echo "Reloading user daemon..."
systemctl --user daemon-reload

echo "Enable and start with:"
echo "  systemctl --user enable --now janus-runtime.service"
echo "Follow logs with:"
echo "  journalctl --user -u janus-runtime.service -f"
