import argparse
import sys
from .api import _base_url, _request_json

def cmd_tui(args: argparse.Namespace) -> int:
    try:
        from textual.app import App, ComposeResult
        from textual.containers import Container, VerticalScroll
        from textual.widgets import Footer, Header, Input, Markdown, Static
    except ModuleNotFoundError:
        print("Textual is not installed. Install dependencies first:", file=sys.stderr)
        print("  pip install -e '.[all]'", file=sys.stderr)
        print("Fallback available: janus repl --no-banner", file=sys.stderr)
        return 1

    class ChatMessage(Static):
        def __init__(self, role: str, text: str, css_class: str) -> None:
            super().__init__(classes=f"message {css_class}")
            self.role = role
            self.text = text

        def compose(self) -> ComposeResult:
            yield Static(self.role, classes="message-title")
            yield Markdown(self.text or " ", classes="message-body")

    class JanusApp(App):
        CSS = """
        Screen {
            background: #111217;
            color: #f2f2f2;
        }

        Header, Footer {
            background: #181a22;
            color: #c9d4ff;
        }

        #main {
            height: 1fr;
            padding: 1 2;
        }

        #banner {
            color: #8be9fd;
            text-style: bold;
            margin-bottom: 1;
        }

        #chat-log {
            height: 1fr;
            border: round #3a3d4f;
            padding: 1 2;
            margin-bottom: 1;
        }

        .message {
            padding: 1 2;
            margin-bottom: 1;
            border: round #4b4f68;
        }

        .user-message {
            border: round #ff79c6;
            background: #17131b;
        }

        .assistant-message {
            border: round #50fa7b;
            background: #101812;
        }

        .system-message {
            border: round #8be9fd;
            background: #10161a;
        }

        .message-title {
            text-style: bold;
            color: #bd93f9;
            margin-bottom: 1;
        }

        .message-body {
            color: #e2e2e2;
        }

        #input-container {
            height: auto;
            border: round #6272a4;
            padding: 1;
            background: #1e1f29;
        }

        Input {
            background: #1e1f29;
            color: #f8f8f2;
            border: none;
        }

        Input:focus {
            border: none;
            background: #282a36;
        }
        """

        BINDINGS = [
            ("ctrl+q", "quit", "Quit"),
            ("ctrl+l", "clear", "Clear Chat"),
        ]

        def compose(self) -> ComposeResult:
            yield Header()
            with Container(id="main"):
                yield Static(
                    "JANUS — Workspace\n"
                    f"Session: {args.session_id} | User: {args.user_id} | Host: {args.host}:{args.port}",
                    id="banner",
                )
                with VerticalScroll(id="chat-log"):
                    pass
                with Container(id="input-container"):
                    yield Input(placeholder="Type a message...", id="chat-input")
            yield Footer()

        def on_mount(self) -> None:
            self.title = "JANUS Runtime TUI"
            self.query_one(Input).focus()
            self.add_message("system", "Welcome! Type your message and press Enter.", "system-message")

        def action_clear(self) -> None:
            chat_log = self.query_one("#chat-log", VerticalScroll)
            chat_log.remove_children()
            self.add_message("system", "Chat cleared.", "system-message")

        def add_message(self, role: str, text: str, css_class: str) -> None:
            chat_log = self.query_one("#chat-log", VerticalScroll)
            msg = ChatMessage(role, text, css_class)
            chat_log.mount(msg)
            chat_log.scroll_end(animate=False)

        def on_input_submitted(self, event: Input.Submitted) -> None:
            message = event.value.strip()
            if not message:
                return

            event.input.value = ""
            self.add_message("user", message, "user-message")
            self.add_message("assistant", "...", "assistant-message")

            self.run_worker(self._send_chat(message), exclusive=True)

        async def _send_chat(self, message: str) -> None:
            base = _base_url(args.host, args.port)
            chat_log = self.query_one("#chat-log", VerticalScroll)
            try:
                response = _request_json(
                    "POST",
                    f"{base}/chat",
                    {
                        "message": message,
                        "session_id": args.session_id,
                        "user_id": args.user_id,
                        "stream": False,
                        "metadata": {
                            "requested_scopes": list(args.scope or []),
                            "permission_grants": [],
                        },
                    },
                )
                text = str(response.get("response", response))
            except Exception as exc:
                text = f"Error: {exc}"
            items = list(chat_log.children)
            if items:
                items[-1].remove()
            self.add_message("assistant", text, "assistant-message")

    JanusApp().run()
    return 0
