import json
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from .format import COLOR_ASSISTANT, COLOR_DIM, COLOR_RESET, COLOR_WHITE, _clean_display_text, _message_width, _print_chat_message

def _base_url(host: str, port: int) -> str:
    return f"http://{host}:{port}"

def _request_json(method: str, url: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
            if not body:
                return {}
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Connection error: {exc}") from exc

class StreamingFormatter:
    """Formatter to stream tokens to the terminal while maintaining the UI box."""
    def __init__(self, role: str, color: str, body_color: str, width: int):
        self.role = role
        self.color = color
        self.body_color = body_color
        self.width = width
        self.current_line_len = 0
        self.word_buffer = ""
        self.started = False

    def start(self) -> None:
        if self.started:
            return
        print(f"{self.color}╭─ {self.role}{COLOR_RESET}")
        print(f"{self.color}│{COLOR_RESET} {self.body_color}", end="", flush=True)
        self.started = True

    def print_token(self, token: str) -> None:
        for char in token:
            if char == '\n':
                print(self.word_buffer, end="")
                self.word_buffer = ""
                print(f"{COLOR_RESET}")
                print(f"{self.color}│{COLOR_RESET} {self.body_color}", end="", flush=True)
                self.current_line_len = 0
            elif char.isspace():
                print(self.word_buffer + char, end="")
                self.current_line_len += len(self.word_buffer) + 1
                self.word_buffer = ""
            else:
                self.word_buffer += char
                if self.current_line_len + len(self.word_buffer) >= self.width:
                    print(f"{COLOR_RESET}")
                    print(f"{self.color}│{COLOR_RESET} {self.body_color}", end="", flush=True)
                    self.current_line_len = 0
        sys.stdout.flush()

    def end(self) -> None:
        if not self.started:
            return
        if self.word_buffer:
            print(self.word_buffer, end="")
            self.word_buffer = ""
        print(f"{COLOR_RESET}")
        print(f"{self.color}╰─{COLOR_RESET}")
        sys.stdout.flush()
        self.started = False

def _stream_ndjson(url: str, payload: Dict[str, Any], *, show_reasoning: bool = False) -> Dict[str, Any]:
    last_assistant_rendered = ""
    pending_reasoning = ""
    
    formatter = StreamingFormatter(
        role="assistant", 
        color=COLOR_ASSISTANT, 
        body_color=COLOR_WHITE, 
        width=_message_width()
    )

    def print_reasoning_once(text: str) -> None:
        cleaned = _clean_display_text(text)
        if cleaned:
            print(f"{COLOR_DIM}[thinking] {cleaned}{COLOR_RESET}")

    req = urllib.request.Request(
        url=url,
        data=json.dumps(payload, ensure_ascii=True).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            content_type = str(resp.headers.get("Content-Type", "")).lower()
            if "application/x-ndjson" not in content_type:
                body = resp.read().decode("utf-8", errors="replace")
                if not body:
                    return {}
                try:
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        if "response" in parsed:
                            parsed["response"] = _clean_display_text(str(parsed.get("response", "")))
                        return parsed
                    return {"status": "error", "detail": parsed}
                except json.JSONDecodeError:
                    return {"status": "error", "detail": body}

            for raw in resp:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                event = json.loads(line)
                event_type = event.get("type")
                if event_type == "chunk":
                    token = str(event.get("token", ""))
                    if not token:
                        continue
                    if not formatter.started:
                        if show_reasoning and pending_reasoning:
                            print_reasoning_once(pending_reasoning)
                            pending_reasoning = ""
                        formatter.start()
                    if "<system-reminder>" not in token and "</system-reminder>" not in token:
                        formatter.print_token(token)
                elif event_type == "reasoning":
                    pending_reasoning += str(event.get("text", ""))
                elif event_type == "assistant_with_tools":
                    content = _clean_display_text(str(event.get("content", "")))
                    reasoning = str(event.get("reasoning", ""))
                    
                    if formatter.started:
                        formatter.end()
                        last_assistant_rendered = content
                    else:
                        if content and content != last_assistant_rendered:
                            if show_reasoning:
                                if pending_reasoning:
                                    print_reasoning_once(pending_reasoning)
                                elif reasoning:
                                    print_reasoning_once(reasoning)
                            _print_chat_message("assistant", content, COLOR_ASSISTANT)
                            last_assistant_rendered = content
                    pending_reasoning = ""
                elif event_type == "reasoning_full":
                    if not pending_reasoning:
                        pending_reasoning = str(event.get("text", ""))
                elif event_type == "error":
                    formatter.end()
                    print(f"\n[stream error] {event.get('message')}: {event.get('detail')}")
                    return {"status": "error", "detail": event.get("detail")}
                elif event_type == "permission_required":
                    formatter.end()
                    tool_name = str(event.get("tool_name", "unknown_scope"))
                    reason = str(event.get("reason", "Permission required."))
                    command = str(event.get("command", "")).strip() or None
                    risk = str(event.get("risk", "")).strip().lower() or None
                    return {
                        "status": "permission_required",
                        "response": f"Permission required for tool scope '{tool_name}'.",
                        "permission": {
                            "tool_name": tool_name,
                            "reason": reason,
                            "command": command,
                            "risk": risk,
                        },
                    }
                elif event_type == "blocked":
                    formatter.end()
                    tool_name = str(event.get("tool_name", "unknown_scope"))
                    return {
                        "status": "blocked",
                        "response": f"Action blocked by policy for tool scope '{tool_name}'.",
                    }
                elif event_type == "done":
                    formatter.end()
                    return {"status": "ok"}
            return {"status": "ok"}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Connection error: {exc}") from exc
