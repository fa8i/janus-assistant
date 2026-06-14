#!/usr/bin/env bash
# Regenerates the embedded CLI logo (src/janus/cli/_logo.py) using oh-my-logo.
# Build-time tooling only: the CLI never invokes Node at runtime.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
OUT="${REPO_ROOT}/src/janus/cli/_logo.py"
TMP_ANSI="$(mktemp)"

command -v npx >/dev/null 2>&1 || { echo "npx (Node.js) is required" >&2; exit 1; }

# Brand gradient: magenta -> blue -> cyan, diagonal.
npx -y oh-my-logo "JANUS" --palette-colors "#ff55ff,#5555ff,#55ffff" -d diagonal --filled --color > "${TMP_ANSI}"

LOGO_SRC="${TMP_ANSI}" python3 - "$OUT" <<'EOF'
import os
import sys
from pathlib import Path

import re

raw = Path(os.environ["LOGO_SRC"]).read_text(encoding="utf-8").rstrip("\n")
ansi = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
lines = raw.split("\n")
# Drop blank lines and cursor-control noise at both ends.
while lines and not ansi.sub("", lines[0]).strip():
    lines.pop(0)
while lines and not ansi.sub("", lines[-1]).strip():
    lines.pop()

body = ",\n".join("    " + repr(line) for line in lines)
content = f'''"""JANUS logo, pre-rendered with oh-my-logo (truecolor ANSI).

Generated asset — do not edit by hand. Regenerate with:
    services/agent-runtime/scripts/generate_logo.sh
(uses: npx oh-my-logo "JANUS" --palette-colors "#ff55ff,#5555ff,#55ffff" -d diagonal --filled --color)
"""

JANUS_LOGO_ANSI_LINES = [
{body},
]
'''
Path(sys.argv[1]).write_text(content, encoding="utf-8")
print(f"Wrote {sys.argv[1]} ({len(lines)} lines)")
EOF

rm -f "${TMP_ANSI}"
