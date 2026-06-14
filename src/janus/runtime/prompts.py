import json
import logging
from pathlib import Path
from typing import Any, Dict

from .automations import HEARTBEAT_SILENCE_TOKEN

logger = logging.getLogger(__name__)

def load_heartbeat_prompt(heartbeat_path: Path) -> str:
    try:
        if heartbeat_path.exists():
            return heartbeat_path.read_text(encoding="utf-8", errors="replace").strip()
    except Exception as exc:
        logger.warning("Unable to read heartbeat prompt '%s': %s", heartbeat_path, exc)
    return "Check pending scheduled work, important upcoming context, failed runs, and user-relevant events."

def build_heartbeat_internal_message(event: Dict[str, Any], heartbeat_path: Path) -> str:
    checklist = load_heartbeat_prompt(heartbeat_path)
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    return (
        "<internal_event type=\"heartbeat\">\n"
        "This is a scheduled main-session heartbeat. The user did not send a message.\n"
        f"If there is nothing important to tell the user, respond exactly {HEARTBEAT_SILENCE_TOKEN}.\n"
        "If there is something relevant, respond with only the user-facing proactive assistant message.\n"
        "Do not claim the user asked for this just now. Do not expose internal mechanics.\n\n"
        f"Heartbeat checklist:\n{checklist}\n\n"
        f"Event payload:\n{json.dumps(payload, ensure_ascii=True, indent=2)}\n"
        "</internal_event>"
    )

def build_automation_internal_message(event: Dict[str, Any]) -> str:
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    instruction = str(payload.get("instruction", "")).strip()
    title = str(payload.get("title", "Scheduled automation")).strip()
    return (
        "<internal_event type=\"automation_run_request\">\n"
        "This is a scheduled automation run. The user did not send a new message.\n"
        "Execute the instruction using available tools only when needed.\n"
        "Return only the final user-facing result. Do not expose tool logs or internal reasoning.\n"
        "Do not represent this event as a user message.\n\n"
        f"Title: {title}\n"
        f"Instruction: {instruction}\n"
        f"Metadata:\n{json.dumps(payload, ensure_ascii=True, indent=2)}\n"
        "</internal_event>"
    )
