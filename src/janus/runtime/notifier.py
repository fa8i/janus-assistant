from __future__ import annotations

import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)


class LinuxNotifier:
    """Best-effort Linux desktop notifications via `notify-send`."""

    def __init__(self, *, enabled: bool = True, app_name: str = "Janus") -> None:
        self.enabled = enabled
        self.app_name = app_name

    def notify(self, *, title: str, message: str) -> bool:
        if not self.enabled:
            logger.info("Notifications disabled", extra={"event": "notification_skipped"})
            return False

        binary = shutil.which("notify-send")
        if binary is None:
            logger.warning(
                "notify-send not found; desktop notification skipped",
                extra={"event": "notification_unavailable"},
            )
            return False

        try:
            subprocess.run(
                [binary, "-a", self.app_name, title, message],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Desktop notification failed: %s", exc,
                extra={"event": "notification_error"},
            )
            return False
