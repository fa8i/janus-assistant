#!/usr/bin/env bash
# Janus installer — isolated, on-PATH install of the `janus` CLI (alias: assistant).
#
# Quick install (once the repo is on GitHub):
#   curl -fsSL https://raw.githubusercontent.com/fa8i/janus-assistant/main/install.sh | bash
#
# From a local checkout:
#   ./install.sh
#
# Overrides (env vars):
#   JANUS_REPO    git repo URL        (default: https://github.com/fa8i/janus-assistant)
#   JANUS_REF     branch/tag/commit   (default: main)
#   JANUS_EXTRAS  pip extras          (default: telegram; e.g. "telegram,voice")
set -euo pipefail

REPO_URL="${JANUS_REPO:-https://github.com/fa8i/janus-assistant}"
REF="${JANUS_REF:-main}"
EXTRAS="${JANUS_EXTRAS:-telegram}"
BIN_DIR="${HOME}/.local/bin"

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m  %s\n' "$*" >&2; exit 1; }

# 1) Python 3.12+
PYTHON="$(command -v python3 || true)"
[ -n "$PYTHON" ] || die "python3 not found. Install Python 3.12+ first."
"$PYTHON" - <<'PY' || die "Janus needs Python 3.12 or newer."
import sys
raise SystemExit(0 if sys.version_info[:2] >= (3, 12) else 1)
PY

# 2) Resolve the package source: a local checkout if we are in one, else the git URL.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$SCRIPT_DIR" ] && grep -q 'name = "janus-assistant"' "$SCRIPT_DIR/pyproject.toml" 2>/dev/null; then
  SRC_DIR="$SCRIPT_DIR"
  SPEC="${SRC_DIR}[${EXTRAS}]"
  say "Installing from local checkout: $SRC_DIR"
else
  SPEC="janus-assistant[${EXTRAS}] @ git+${REPO_URL}.git@${REF}"
  say "Installing from git+${REPO_URL}.git@${REF}"
fi

# 3) Prefer pipx (isolated, self-managing, on PATH). Fall back to a managed venv.
if command -v pipx >/dev/null 2>&1; then
  say "Using pipx"
  pipx install --force "$SPEC"
  pipx ensurepath >/dev/null 2>&1 || true
else
  warn "pipx not found; using a managed virtualenv instead."
  APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/janus/app"
  say "Creating virtualenv at $APP_DIR/venv"
  "$PYTHON" -m venv "$APP_DIR/venv"
  "$APP_DIR/venv/bin/python" -m pip install -q --upgrade pip
  "$APP_DIR/venv/bin/python" -m pip install -q "$SPEC"
  mkdir -p "$BIN_DIR"
  for name in janus assistant; do
    ln -sf "$APP_DIR/venv/bin/$name" "$BIN_DIR/$name"
  done
  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) warn "Add $BIN_DIR to your PATH:  export PATH=\"$BIN_DIR:\$PATH\"" ;;
  esac
fi

say "Done. Get started with:  janus onboard"
