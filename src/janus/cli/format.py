import os
import re
import shutil
import sys
import textwrap
from typing import List

COLOR_RESET = "\033[0m"
COLOR_DIM = "\033[90m"
COLOR_USER = "\033[94m"
COLOR_ASSISTANT = "\033[92m"
COLOR_WARN = "\033[93m"
COLOR_ERROR = "\033[91m"
COLOR_MAGENTA = "\033[95m"
COLOR_CYAN = "\033[96m"
COLOR_BLUE = "\033[94m"
COLOR_WHITE = "\033[97m"

def _gradient_line(text: str, colors: List[str]) -> str:
    if not text or not colors:
        return text
    width = len(text)
    first = max(1, width // 3)
    second = max(first + 1, (width * 2) // 3)
    return (
        f"{colors[0]}{text[:first]}"
        f"{colors[min(1, len(colors) - 1)]}{text[first:second]}"
        f"{colors[min(2, len(colors) - 1)]}{text[second:]}"
        f"{COLOR_RESET}"
    )

def _terminal_rule(label: str = "") -> str:
    width = max(60, min(shutil.get_terminal_size((100, 24)).columns, 120))
    if not label:
        return f"{COLOR_DIM}{'-' * width}{COLOR_RESET}"
    text = f" {label} "
    left = max(2, (width - len(text)) // 2)
    right = max(2, width - left - len(text))
    return f"{COLOR_DIM}{'-' * left}{COLOR_RESET}{COLOR_WHITE}{text}{COLOR_RESET}{COLOR_DIM}{'-' * right}{COLOR_RESET}"

def _message_width() -> int:
    return max(24, shutil.get_terminal_size((100, 24)).columns - 4)

def _clean_display_text(text: str) -> str:
    cleaned = re.sub(r"<\s*system-reminder\b[^>]*>.*?<\s*/\s*system-reminder\s*>", "", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<\s*system-reminder\b.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()

def _normalize_reasoning_text(text: str) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    return compact

def _wrap_message_lines(text: str, *, width: int) -> List[str]:
    wrapped: List[str] = []
    for raw_line in str(text).splitlines() or [""]:
        if not raw_line:
            wrapped.append("")
            continue
        wrapped.extend(
            textwrap.wrap(
                raw_line,
                width=width,
                replace_whitespace=False,
                drop_whitespace=False,
                break_long_words=False,
                break_on_hyphens=False,
            )
            or [raw_line]
        )
    return wrapped

def _print_chat_message(
    label: str,
    text: str,
    color: str,
    *,
    dim_body: bool = False,
    extra_newline: bool = True,
) -> None:
    body_color = COLOR_DIM if dim_body else COLOR_WHITE
    cleaned = _clean_display_text(str(text))
    if not cleaned:
        return
    print(f"{color}╭─ {label}{COLOR_RESET}")
    for line in _wrap_message_lines(cleaned, width=_message_width()):
        print(f"{color}│{COLOR_RESET} {body_color}{line}{COLOR_RESET}")
    print(f"{color}╰─{COLOR_RESET}")
    if extra_newline:
        print()

# Plain fallback for terminals without color support (NO_COLOR, dumb, pipes).
JANUS_BANNER = [
    r"     _   _    _   _ _   _ ____  ",
    r"    | | / \  | \ | | | | / ___| ",
    r" _  | |/ _ \ |  \| | | | \___ \ ",
    r"| |_| / ___ \| |\  | |_| |___) |",
    r" \___/_/   \_\_| \_|\___/|____/ ",
]


def _color_capable() -> bool:
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("TERM", "") == "dumb":
        return False
    return sys.stdout.isatty()


def _print_janus_logo() -> None:
    print()
    if _color_capable():
        from ._logo import JANUS_LOGO_ANSI_LINES

        for line in JANUS_LOGO_ANSI_LINES:
            print(line)
    else:
        for line in JANUS_BANNER:
            print(line)


def _print_repl_banner(*, host: str, port: int, session_id: str, stream: bool) -> None:
    from janus.i18n import t

    _print_janus_logo()
    tagline = t("your personal assistant", "tu asistente personal")
    print(f"{COLOR_DIM}JANUS — {tagline}{COLOR_RESET}")
    print(f"\n{COLOR_DIM}Target:{COLOR_RESET} {host}:{port} {COLOR_DIM}|{COLOR_RESET} {COLOR_DIM}Session:{COLOR_RESET} {session_id}")
    print(
        f"{COLOR_DIM}Mode:{COLOR_RESET} {'stream' if stream else 'batch'} {COLOR_DIM}|{COLOR_RESET} "
        + t("Type /help for commands, /status for state", "Escribe /help para comandos, /status para el estado")
        + "\n"
    )
