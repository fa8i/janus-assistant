"""Test bootstrap: hermetic environment + src/ import fallback.

Every test run gets an isolated, seeded JANUS_HOME in a temp directory so the
suite can NEVER read or mutate a personal configuration (checkout .env,
data/mcp_connectors.json, SQLite stores) and never holds real credentials.
This must happen at import time, before any test module imports
janus.runtime.main (which instantiates the runtime against JANUS_HOME).
"""

import os
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

try:
    import janus  # noqa: F401
except ImportError:
    sys.path.insert(0, str(SRC))

# --- Hermetic home -----------------------------------------------------------
_TEST_HOME = Path(tempfile.mkdtemp(prefix="janus-test-home-"))
os.environ["JANUS_HOME"] = str(_TEST_HOME)
os.environ.setdefault("AGENT_RUNTIME_MODE", "stub")
os.environ.setdefault("AGENT_NOTIFICATIONS_ENABLED", "false")

# Drop any real credentials/tokens inherited from the developer shell so no
# test can accidentally contact production services.
for _var in (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_API_KEY",
    "TELEGRAM_ALLOWED_USER_ID",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "BRAVE_API_KEY",
    "OUTLOOK_CLIENT_ID",
    "OUTLOOK_TENANT_ID",
    "OUTLOOK_REFRESH_TOKEN",
    "CALDAV_BASE_URL",
    "CALDAV_USERNAME",
    "CALDAV_PASSWORD",
    "JANUS_PROFILE",
):
    os.environ.pop(_var, None)

from janus import paths  # noqa: E402

paths.reset_cached_paths()
paths.seed_defaults(_TEST_HOME)
