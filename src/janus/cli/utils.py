import sys
import threading
import urllib.parse
from typing import Optional

from .api import _base_url, _request_json
from .format import COLOR_ASSISTANT, COLOR_RESET, COLOR_WARN, _clean_display_text, _print_chat_message

def _new_session_id() -> str:
    import uuid
    return f"sess-{uuid.uuid4().hex[:10]}"

def _apply_permission_decision(base: str, user_id: str, tool_name: str, decision: str) -> None:
    _request_json(
        "POST",
        f"{base}/permissions/decision",
        {"user_id": user_id, "tool_name": tool_name, "decision": decision},
    )

def _resolve_permission_interactively(
    scope: str,
    reason: str = "",
    *,
    command: Optional[str] = None,
    risk: Optional[str] = None,
) -> str:
    print("--- permission review ---")
    print(f"scope: {scope}")
    if command:
        print(f"command: {command}")
    if risk:
        if risk == "high":
            print(f"{COLOR_WARN}risk: {risk.upper()} (destructive or system-level command){COLOR_RESET}")
        elif risk == "medium":
            print(f"{COLOR_WARN}risk: {risk.upper()} (writes or modifies files/system state){COLOR_RESET}")
        else:
            print(f"risk: {risk.upper()}")
    if reason:
        print(f"reason: {reason}")
    if scope == "shell_command":
        print("action: [y] execute once, [d] deny always, [n] cancel")
    else:
        print("action: [y] allow once, [a] allow always, [d] deny always, [n] cancel")
    try:
        choice = input("> ").strip().lower()
    except EOFError:
        return "cancel"
    if choice in {"y", "yes"}:
        return "allow_once"
    if scope == "shell_command" and choice in {"a", "always"}:
        print("'allow always' is disabled for shell commands; applying allow once.")
        return "allow_once"
    if choice in {"a", "always"}:
        return "allow_always"
    if choice in {"d", "deny"}:
        return "deny_always"
    return "cancel"

def _clear_pending_user_prompt() -> None:
    if not sys.stdout.isatty():
        print()
        return
    # Move from the input line to the prompt header line, then clear both lines.
    sys.stdout.write("\r\033[2K\033[1A\r\033[2K")
    sys.stdout.flush()

def _start_proactive_event_poller(*, host: str, port: int, user_id: str, session_id: str, interval_seconds: int = 15) -> threading.Event:
    stop_event = threading.Event()
    base = _base_url(host, port)

    def loop() -> None:
        while not stop_event.wait(max(5, interval_seconds)):
            try:
                query = urllib.parse.urlencode(
                    {"user_id": user_id, "session_id": session_id, "status": "pending", "limit": 10}
                )
                response = _request_json("GET", f"{base}/conversation/events?{query}")
                events = response.get("events", []) if isinstance(response, dict) else []
                if not isinstance(events, list):
                    continue
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    content = _clean_display_text(str(event.get("content", "")))
                    if content:
                        _clear_pending_user_prompt()
                        _print_chat_message("assistant", content, COLOR_ASSISTANT)
                    event_id = event.get("id")
                    if isinstance(event_id, int):
                        _request_json("POST", f"{base}/conversation/events/{event_id}/seen", {"user_id": user_id})
            except Exception:
                continue

    thread = threading.Thread(target=loop, name="assistant-proactive-events", daemon=True)
    thread.start()
    return stop_event
