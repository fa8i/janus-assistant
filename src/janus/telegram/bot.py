import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import re
import sys
import uuid
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any, Dict

import httpx
from dotenv import load_dotenv
from google import genai
from google.genai import types
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from janus import paths
from janus.i18n import t
from janus.runtime.model_defaults import get_model_preset

# JANUS_HOME (or legacy AGENT_REPO_ROOT) resolves to the checkout in dev/VPS
# mode and to ~/.local/share/janus on installed setups.
REPO_ROOT = paths.janus_home()

# Load environment variables only from JANUS_HOME, never from an arbitrary
# cwd: a different working directory must not leak another install's .env.
_home_env = paths.env_file()
if _home_env.exists():
    load_dotenv(dotenv_path=str(_home_env), override=False)

# Token may legitimately be absent at import time (tests, optional bridge);
# main() refuses to start without it.
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_API_KEY") or os.getenv("TELEGRAM_BOT_TOKEN") or ""
TELEGRAM_ALLOWED_USER_ID = os.getenv("TELEGRAM_ALLOWED_USER_ID")
AGENT_RUNTIME_URL = os.getenv("AGENT_RUNTIME_URL", "http://localhost:8787").rstrip("/")
TELEGRAM_MESSAGE_LIMIT = int(os.getenv("TELEGRAM_MESSAGE_LIMIT", "3900"))
TELEGRAM_FILE_SIZE_LIMIT_MB = int(os.getenv("TELEGRAM_FILE_SIZE_LIMIT_MB", "45"))


def append_visible_stream_text(buffer: str, token: str) -> str:
    """Append streamed text, repairing sentences glued across chunk boundaries.

    Some providers emit consecutive sentences in separate chunks without any
    separator. When the buffer ends a sentence and the next chunk starts a new
    one directly (uppercase/¿¡ with no leading whitespace), insert a paragraph
    break. Mid-word continuations are concatenated untouched.
    """
    if not token:
        return buffer
    if not buffer:
        return token
    if (
        buffer[-1] in ".!?…"
        and not buffer.endswith("...")
        and not token[0].isspace()
        and (token[0].isupper() or token[0] in "¿¡")
    ):
        return buffer + "\n\n" + token
    return buffer + token
SPEECH_TO_TEXT_MODEL = os.getenv("TELEGRAM_SPEECH_TO_TEXT_MODEL", "gemini-2.5-flash")

# Voice transcription backend: "gemini" (cloud, needs GEMINI_API_KEY), "whisper"
# (local, CPU/RAM cost, needs the `voice` extra), or "off".
VOICE_BACKEND = os.getenv("AGENT_VOICE_BACKEND", "gemini").strip().lower()
WHISPER_MODEL = os.getenv("AGENT_WHISPER_MODEL", "base").strip()

# Gemini is only needed for cloud voice transcription; the bot works without it.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# Lazily-loaded local Whisper model (only when VOICE_BACKEND == "whisper").
_whisper_model: Any = None


def _load_whisper_model() -> Any:
    """Load (and cache) the local Whisper model. Raises if the extra is missing."""
    global _whisper_model
    if _whisper_model is None:
        import whisper  # provided by the optional `voice` extra (openai-whisper)
        _whisper_model = whisper.load_model(WHISPER_MODEL)
    return _whisper_model


def voice_transcription_ready() -> bool:
    """True when the configured voice backend can transcribe right now."""
    if VOICE_BACKEND == "whisper":
        try:
            import whisper  # noqa: F401
            return True
        except Exception:
            return False
    if VOICE_BACKEND == "gemini":
        return gemini_client is not None
    return False

# Keep compatibility with messages like: [Imagen: sandbox/telegram_photos/<file>]
TELEGRAM_SANDBOX_DIR = Path(
    os.getenv("AGENT_TELEGRAM_SANDBOX_DIR", str(REPO_ROOT / "sandbox"))
).expanduser().resolve()
PHOTOS_DIR = Path(
    os.getenv("AGENT_TELEGRAM_PHOTOS_DIR", str(TELEGRAM_SANDBOX_DIR / "telegram_photos"))
).expanduser().resolve()
VOICE_DIR = Path(
    os.getenv("AGENT_TELEGRAM_VOICE_DIR", str(TELEGRAM_SANDBOX_DIR / "telegram_voice"))
).expanduser().resolve()
FILES_DIR = Path(
    os.getenv("AGENT_TELEGRAM_FILES_DIR", str(TELEGRAM_SANDBOX_DIR / "telegram_files"))
).expanduser().resolve()


def _ensure_media_dirs() -> None:
    for directory in (PHOTOS_DIR, VOICE_DIR, FILES_DIR):
        directory.mkdir(parents=True, exist_ok=True)

_allowed_roots_raw = os.getenv(
    "TELEGRAM_FILE_ALLOWED_ROOTS",
    f"{REPO_ROOT}:{TELEGRAM_SANDBOX_DIR}:/tmp",
)
TELEGRAM_FILE_ALLOWED_ROOTS = [
    Path(item).expanduser().resolve()
    for item in _allowed_roots_raw.split(":")
    if item.strip()
]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

# Silence noisy libraries in bot process
for noisy in ["apscheduler", "httpx", "telegram", "google_genai", "google"]:
    logging.getLogger(noisy).setLevel(logging.WARNING)
    for sub in logging.root.manager.loggerDict:
        if sub.startswith(noisy + "."):
            logging.getLogger(sub).setLevel(logging.WARNING)

logger = logging.getLogger(__name__)

# In-memory session tracking
# Maps chat_id -> {"session_id": str, "grants": set, "last_message": str, "busy": bool}
sessions: Dict[int, Dict[str, Any]] = {}

SYSTEM_REMINDER_START = "<system-reminder>"
SYSTEM_REMINDER_END = "</system-reminder>"


class SystemReminderStreamFilter:
    """
    Removes <system-reminder>...</system-reminder> blocks from streamed text.

    This must be stateful because stream chunks can split tags across boundaries.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._inside_system_reminder = False

    @staticmethod
    def _suffix_prefix_len(text: str, prefix: str) -> int:
        max_len = min(len(text), len(prefix) - 1)
        for n in range(max_len, 0, -1):
            if text[-n:] == prefix[:n]:
                return n
        return 0

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""

        self._pending += chunk
        output: list[str] = []

        while self._pending:
            if self._inside_system_reminder:
                end_idx = self._pending.find(SYSTEM_REMINDER_END)
                if end_idx == -1:
                    keep = self._suffix_prefix_len(self._pending, SYSTEM_REMINDER_END)
                    self._pending = self._pending[-keep:] if keep else ""
                    break

                self._pending = self._pending[end_idx + len(SYSTEM_REMINDER_END) :]
                self._inside_system_reminder = False
                continue

            start_idx = self._pending.find(SYSTEM_REMINDER_START)
            if start_idx == -1:
                keep = self._suffix_prefix_len(self._pending, SYSTEM_REMINDER_START)
                if keep:
                    output.append(self._pending[:-keep])
                    self._pending = self._pending[-keep:]
                else:
                    output.append(self._pending)
                    self._pending = ""
                break

            output.append(self._pending[:start_idx])
            self._pending = self._pending[start_idx + len(SYSTEM_REMINDER_START) :]
            self._inside_system_reminder = True

        return "".join(output)

    def flush(self) -> str:
        if self._inside_system_reminder:
            self._pending = ""
            return ""

        text = self._pending
        self._pending = ""
        return text


def get_session(chat_id: int) -> Dict[str, Any]:
    if chat_id not in sessions:
        sessions[chat_id] = {
            "session_id": f"telegram-{chat_id}",
            "grants": set(),
            "last_message": "",
            "busy": False,
            "status": "idle",
        }
    return sessions[chat_id]


def is_chat_busy(chat_id: int) -> bool:
    return bool(get_session(chat_id).get("busy", False))


async def reply_busy(chat_id: int, bot: Any) -> None:
    await bot.send_message(
        chat_id=chat_id,
        text="Sigo trabajando. Puedes mandar una instrucción y la aplicaré en el próximo punto seguro.",
    )


def parse_interrupt_message(message: str) -> tuple[str, str]:
    text = message.strip()
    lowered = text.lower()
    for command, mode in (
        ("/cancel", "cancel"),
        ("/redirect", "redirect"),
        ("/queue", "queue"),
        ("/inject", "inject"),
    ):
        if lowered == command or lowered.startswith(command + " "):
            return mode, text[len(command) :].strip()
    return "inject", text


async def send_runtime_interrupt(chat_id: int, bot: Any, message: str) -> None:
    sess = get_session(chat_id)
    mode, interrupt_message = parse_interrupt_message(message)
    session_id = str(sess["session_id"])
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{AGENT_RUNTIME_URL}/sessions/{chat_id}/{session_id}/interrupt",
                json={"mode": mode, "message": interrupt_message},
            )
            response.raise_for_status()
    except Exception as exc:
        logger.exception("Unable to send runtime interrupt chat_id=%s mode=%s", chat_id, mode)
        await bot.send_message(chat_id=chat_id, text=f"No he podido enviar la interrupción: {exc}")
        return

    labels = {
        "cancel": "Cancelación solicitada. Se aplicará en el próximo punto seguro.",
        "redirect": "Redirección recibida. Se aplicará en el próximo punto seguro.",
        "queue": "Mensaje encolado. Lo procesaré al terminar la respuesta actual.",
        "inject": "Instrucción recibida. La aplicaré en el próximo punto seguro.",
    }
    await bot.send_message(chat_id=chat_id, text=labels.get(mode, "Interrupción recibida."))


def is_allowed(update: Update) -> bool:
    if not TELEGRAM_ALLOWED_USER_ID:
        return True
    user_id = str(update.effective_user.id) if update.effective_user else ""
    return user_id == TELEGRAM_ALLOWED_USER_ID


def truncate_telegram_text(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    if len(text) <= limit:
        return text

    suffix = "\n\n[Respuesta truncada por límite de Telegram. Se muestra el final.]"
    available = max(0, limit - len(suffix))
    return text[-available:] + suffix


MEDIA_MARKER_RE = re.compile(r"^\s*MEDIA:\s*(\S[^\n]*)\s*$", re.IGNORECASE)
FILE_MARKER_RE = re.compile(r"\[(?:Archivo|File|Adjunto|Attachment):\s*([^\]\n]+?)\]", re.IGNORECASE)
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ANIMATION_MIME_TYPES = {"image/gif"}
VOICE_MIME_TYPES = {"audio/ogg", "audio/opus"}


def safe_telegram_filename(raw_name: str | None, *, fallback_prefix: str, fallback_ext: str = "") -> str:
    name = (raw_name or "").strip()
    if not name:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        return f"{fallback_prefix}_{ts}{fallback_ext}"

    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._")
    if not name:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        return f"{fallback_prefix}_{ts}{fallback_ext}"
    return name[:180]


def sandbox_relative_path(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def incoming_file_marker(path: Path, mime_type: str | None = None) -> str:
    rel_path = sandbox_relative_path(path)
    mime_type = mime_type or mimetypes.guess_type(str(path))[0] or ""
    if mime_type.startswith("image/"):
        return f"[Imagen: {rel_path}]"
    if mime_type.startswith("audio/"):
        return f"[Audio: {rel_path}]"
    if mime_type.startswith("video/"):
        return f"[Video: {rel_path}]"
    return f"[Archivo: {rel_path}]"


def extract_file_markers(text: str) -> tuple[str, list[Path]]:
    paths: list[Path] = []

    cleaned_lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            cleaned_lines.append(line)
            continue

        if not in_fence:
            media_match = MEDIA_MARKER_RE.match(line)
            if media_match:
                raw_path = media_match.group(1).strip().strip('"').strip("'").strip("`")
                if raw_path:
                    paths.append(Path(raw_path))
                continue

            def _replace_file(match: re.Match[str]) -> str:
                raw_path = match.group(1).strip().strip('"').strip("'").strip("`")
                if raw_path:
                    paths.append(Path(raw_path))
                return ""

            line = FILE_MARKER_RE.sub(_replace_file, line)

        cleaned_lines.append(line)

    cleaned = "\n".join(cleaned_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, paths


def resolve_sendable_file(raw_path: Path) -> tuple[Path | None, str | None]:
    raw_text = str(raw_path).strip()
    if raw_text.startswith("file://"):
        raw_text = raw_text[len("file://") :]

    candidate = Path(raw_text).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (REPO_ROOT / candidate).resolve()

    allowed = False
    for root in TELEGRAM_FILE_ALLOWED_ROOTS:
        try:
            if os.path.commonpath([str(root), str(resolved)]) == str(root):
                allowed = True
                break
        except ValueError:
            continue
    if not allowed:
        return None, f"Ruta no permitida para envío por Telegram: {raw_path}"
    if not resolved.exists() or not resolved.is_file():
        return None, f"Archivo no encontrado: {raw_path}"
    size_limit = TELEGRAM_FILE_SIZE_LIMIT_MB * 1024 * 1024
    try:
        size = resolved.stat().st_size
    except OSError as exc:
        return None, f"No puedo leer el archivo {raw_path}: {exc}"
    if size > size_limit:
        return None, f"Archivo demasiado grande para Telegram ({size} bytes): {raw_path}"
    return resolved, None


async def send_marked_files(bot: Any, *, chat_id: int, raw_paths: list[Path], captions: dict[str, str] | None = None) -> None:
    sent: set[str] = set()
    captions = captions or {}
    for raw_path in raw_paths:
        logger.info("Telegram MEDIA requested chat_id=%s raw_path=%s", chat_id, raw_path)
        resolved, error = resolve_sendable_file(raw_path)
        if error:
            logger.warning("Telegram MEDIA rejected chat_id=%s raw_path=%s error=%s", chat_id, raw_path, error)
            await bot.send_message(chat_id=chat_id, text=error)
            continue
        if resolved is None:
            continue
        key = str(resolved)
        if key in sent:
            continue
        sent.add(key)

        caption = captions.get(str(raw_path), captions.get(str(resolved), resolved.name))[:1024]
        mime_type, _ = mimetypes.guess_type(str(resolved))
        try:
            logger.info(
                "Telegram sending MEDIA chat_id=%s path=%s mime=%s size=%s",
                chat_id,
                resolved,
                mime_type,
                resolved.stat().st_size,
            )
            if mime_type in ANIMATION_MIME_TYPES:
                with resolved.open("rb") as fh:
                    await bot.send_animation(chat_id=chat_id, animation=fh, filename=resolved.name, caption=caption)
            elif mime_type and mime_type.startswith("image/"):
                with resolved.open("rb") as fh:
                    await bot.send_photo(chat_id=chat_id, photo=fh, caption=caption)
            elif mime_type and mime_type.startswith("video/"):
                with resolved.open("rb") as fh:
                    await bot.send_video(chat_id=chat_id, video=fh, filename=resolved.name, caption=caption)
            elif mime_type in VOICE_MIME_TYPES:
                with resolved.open("rb") as fh:
                    await bot.send_voice(chat_id=chat_id, voice=fh, caption=caption)
            elif mime_type and mime_type.startswith("audio/"):
                with resolved.open("rb") as fh:
                    await bot.send_audio(chat_id=chat_id, audio=fh, filename=resolved.name, caption=caption)
            elif resolved.suffix.lower() in IMAGE_SUFFIXES:
                with resolved.open("rb") as fh:
                    await bot.send_photo(chat_id=chat_id, photo=fh, caption=caption)
            else:
                with resolved.open("rb") as fh:
                    await bot.send_document(
                        chat_id=chat_id,
                        document=fh,
                        filename=resolved.name,
                        caption=caption,
                    )
            logger.info("Telegram MEDIA sent chat_id=%s path=%s", chat_id, resolved)
        except Exception as exc:
            logger.exception("Unable to send file via Telegram chat_id=%s path=%s", chat_id, resolved)
            await bot.send_message(chat_id=chat_id, text=f"No he podido enviar `{resolved}`: {exc}")


def render_model_text_as_telegram_html(text: str) -> str:
    """
    Renderiza respuesta del modelo a HTML seguro para Telegram.

    Soporta:
      **texto**          -> <b>texto</b>
      `codigo inline`    -> <code>codigo inline</code>
      ```codigo bloque``` -> <pre>codigo bloque</pre>

    Orden estricto para evitar falsos positivos:
     1. Extraer bloques de codigo (```...```)
     2. Extraer codigo inline (`...`)
     3. Extraer negrita (**...**)
     4. HTML escape del resto
     5. Restaurar en orden inverso
    """
    prefix = "__MDPL_"
    placeholders: Dict[str, str] = {}
    counter = 0

    def _key() -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}{counter}__"

    # 1. Fenced code blocks ```...``` (con o sin lenguaje)
    def _replace_fence(m: re.Match[str]) -> str:
        k = _key()
        code = m.group(2)
        placeholders[k] = f"<pre>{escape(code)}</pre>"
        return k

    text = re.sub(
        r'```(\w+)?\n?(.*?)```',
        _replace_fence,
        text,
        flags=re.DOTALL,
    )

    # 2. Inline code `...`
    def _replace_code(m: re.Match[str]) -> str:
        k = _key()
        placeholders[k] = f"<code>{escape(m.group(1))}</code>"
        return k

    text = re.sub(r'`([^`]+)`', _replace_code, text)

    # 3. Bold **...**
    def _replace_bold(m: re.Match[str]) -> str:
        k = _key()
        placeholders[k] = f"<b>{escape(m.group(1))}</b>"
        return k

    text = re.sub(
        r'\*\*([^\n*][^\n]*?[^\n*]?)\*\*',
        _replace_bold,
        text,
    )

    # 4. HTML escape del texto restante
    rendered = escape(text)

    # 5. Restaurar placeholders en orden inverso (negrita <- inline <- fence)
    for key, value in reversed(list(placeholders.items())):
        rendered = rendered.replace(escape(key), value)

    return rendered

async def edit_message_model_text(
    bot: Any,
    *,
    chat_id: int,
    message_id: int,
    text: str,
) -> None:
    display_text = truncate_telegram_text(text)
    rendered = render_model_text_as_telegram_html(display_text)

    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=rendered,
            parse_mode="HTML",
        )
    except Exception:
        logger.debug(
            "Unable to edit Telegram message as HTML chat_id=%s message_id=%s",
            chat_id,
            message_id,
            exc_info=True,
        )

        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=display_text,
            )
        except Exception:
            logger.debug(
                "Unable to edit Telegram message as plain text chat_id=%s message_id=%s",
                chat_id,
                message_id,
                exc_info=True,
            )


def get_context_args(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    return list(context.args or [])


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        if update.effective_message:
            await update.effective_message.reply_text("Access denied.")
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await update.effective_message.reply_text(
            "No puedo reiniciar la sesión mientras estoy ejecutando una respuesta. Espera a que termine."
        )
        return

    sess = get_session(chat_id)

    await update.effective_message.reply_text(
        t(
            "*JANUS* — your personal assistant.\n\n"
            "Just write to me and I'll answer; I can also run tools, remember "
            "things and schedule tasks on your machine.\n\n"
            "Current session:\n`{sid}`\n\n"
            "Useful commands:\n"
            "/status - bot, runtime and model state\n"
            "/model - show or switch the model (/pro, /flash)\n"
            "/mcp - MCP connector states\n"
            "/profile - profiles and how to switch\n"
            "/new - fresh session · /reset - wipe session memory\n"
            "/session <id> - switch session · /grants - temporary permissions\n"
            "/queue /redirect /cancel - manage a running task\n"
            "/doctor - connectivity check · /help - this message",
            "*JANUS* — tu asistente personal.\n\n"
            "Escríbeme y te respondo; también puedo ejecutar herramientas, "
            "recordar cosas y programar tareas en tu máquina.\n\n"
            "Sesión actual:\n`{sid}`\n\n"
            "Comandos útiles:\n"
            "/status - estado del bot, runtime y modelo\n"
            "/model - ver o cambiar el modelo (/pro, /flash)\n"
            "/mcp - estado de los conectores MCP\n"
            "/profile - perfiles y cómo cambiar\n"
            "/new - sesión nueva · /reset - borrar memoria de la sesión\n"
            "/session <id> - cambiar de sesión · /grants - permisos temporales\n"
            "/queue /redirect /cancel - gestionar una tarea en curso\n"
            "/doctor - comprobar conexión · /help - este mensaje",
            sid=sess["session_id"],
        ),
        parse_mode="Markdown",
    )


async def reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await update.effective_message.reply_text(
            "No puedo reiniciar la sesión mientras estoy ejecutando una respuesta. Espera a que termine."
        )
        return

    sess = get_session(chat_id)

    payload = {
        "message": "/reset",
        "session_id": sess["session_id"],
        "user_id": str(chat_id),
        "stream": True,
        "metadata": {
            "requested_scopes": [],
            "permission_grants": [],
        },
    }

    try:
        reply_text = ""

        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", f"{AGENT_RUNTIME_URL}/chat", json=payload) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    raise RuntimeError(f"Runtime HTTP {response.status_code}: {body.decode(errors='replace')}")

                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue

                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue

                    event_type = event.get("type")

                    if event_type == "chunk":
                        reply_text = append_visible_stream_text(reply_text, str(event.get("token", "")))
                    elif event_type == "error":
                        reply_text = f"Error al reiniciar la sesión: {event.get('message')}"
                        break

        sess["grants"].clear()
        sess["last_message"] = ""

        await update.effective_message.reply_text(reply_text.strip() or "Sesión reiniciada.")

    except Exception as exc:
        logger.exception("Error resetting Telegram session %s", chat_id)
        await update.effective_message.reply_text(f"Error al reiniciar la sesión: {exc}")


async def new_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await update.effective_message.reply_text(
            "No puedo crear una sesión nueva mientras estoy ejecutando una respuesta. Espera a que termine."
        )
        return

    sess = get_session(chat_id)

    sess["session_id"] = f"telegram-{chat_id}-{uuid.uuid4().hex[:10]}"
    sess["grants"].clear()
    sess["last_message"] = ""

    await update.effective_message.reply_text(
        f"Nueva sesión creada:\n`{sess['session_id']}`",
        parse_mode="Markdown",
    )


async def session_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await update.effective_message.reply_text(
            "No puedo cambiar de sesión mientras estoy ejecutando una respuesta. Espera a que termine."
        )
        return

    sess = get_session(chat_id)
    args = get_context_args(context)

    if args:
        new_session_id = " ".join(args).strip()

        if new_session_id:
            sess["session_id"] = new_session_id
            sess["grants"].clear()
            sess["last_message"] = ""

            await update.effective_message.reply_text(
                f"Session ID actualizado:\n`{sess['session_id']}`",
                parse_mode="Markdown",
            )
            return

    await update.effective_message.reply_text(
        f"Session ID actual:\n`{sess['session_id']}`",
        parse_mode="Markdown",
    )


async def show_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    sess = get_session(chat_id)
    agent_model = "unknown"

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(f"{AGENT_RUNTIME_URL}/health")
            response.raise_for_status()
            health = response.json()
        if isinstance(health, dict):
            agent_model = str(health.get("model") or "unknown")
    except Exception:
        logger.warning("Unable to fetch runtime health for /show", exc_info=True)

    state = {
        "user_id": str(chat_id),
        "session_id": sess["session_id"],
        "agent_model": agent_model,
        "speech_to_text_model": SPEECH_TO_TEXT_MODEL,
        "grants": sorted(list(sess["grants"])),
        "runtime_url": AGENT_RUNTIME_URL,
        "repo_root": str(REPO_ROOT),
        "photos_dir": str(PHOTOS_DIR),
        "voice_dir": str(VOICE_DIR),
        "has_last_message": bool(sess.get("last_message")),
        "busy": bool(sess.get("busy", False)),
        "status": str(sess.get("status", "idle")),
    }

    await update.effective_message.reply_text(
        f"```json\n{json.dumps(state, ensure_ascii=False, indent=2)}\n```",
        parse_mode="Markdown",
    )


async def grants_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    sess = get_session(chat_id)
    args = get_context_args(context)

    if args and args[0].strip().lower() == "clear":
        sess["grants"].clear()
        await update.effective_message.reply_text("Permisos temporales limpiados.")
        return

    grants = sorted(list(sess["grants"]))

    if not grants:
        await update.effective_message.reply_text("No hay permisos temporales concedidos en esta sesión.")
        return

    await update.effective_message.reply_text(
        "Permisos temporales:\n" + "\n".join(f"- {scope}" for scope in grants)
    )


async def doctor_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_message:
        return

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{AGENT_RUNTIME_URL}/health")

            if response.status_code == 404:
                response = await client.get(f"{AGENT_RUNTIME_URL}/openapi.json")

        if response.status_code == 200:
            await update.effective_message.reply_text(f"Runtime OK.\nURL: {AGENT_RUNTIME_URL}")
        else:
            await update.effective_message.reply_text(
                f"Runtime responde, pero con HTTP {response.status_code}.\nURL: {AGENT_RUNTIME_URL}"
            )

    except Exception as exc:
        logger.exception("Runtime doctor failed")
        await update.effective_message.reply_text(
            t(
                "I can't reach the runtime:\n{err}\n\nStart it on the host with: janus serve",
                "No puedo conectar con el runtime:\n{err}\n\nArráncalo en el equipo con: janus serve",
                err=str(exc),
            )
        )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    sess = get_session(chat_id)

    runtime_line = t("runtime: unreachable ({url})", "runtime: no responde ({url})", url=AGENT_RUNTIME_URL)
    model_line = ""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{AGENT_RUNTIME_URL}/health")
        if response.status_code == 200:
            data = response.json()
            runtime_line = t("runtime: OK (mode={m})", "runtime: OK (modo={m})", m=data.get("mode", "?"))
            model_line = f"{data.get('provider', '?')}/{data.get('model', '?')}"
    except Exception:
        pass

    lines = [
        "*JANUS* /status",
        runtime_line,
    ]
    if model_line:
        lines.append(t("model: {m}", "modelo: {m}", m=model_line))
    lines.append(t("session: `{s}`", "sesión: `{s}`", s=sess["session_id"]))
    lines.append(t("busy: {b}", "ocupado: {b}", b=str(bool(sess.get("busy")))))
    grants = sorted(sess.get("grants") or [])
    if grants:
        lines.append(t("grants: {g}", "permisos: {g}", g=", ".join(grants)))
    lines.append(
        t("voice: {v}", "voz: {v}", v=t("on", "activa") if gemini_client else t("off", "desactivada"))
    )
    await update.effective_message.reply_text("\n".join(lines), parse_mode="Markdown")


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_message:
        return
    data = paths.load_profiles()
    active = paths.active_profile_name()
    lines = [t("*JANUS profiles*", "*Perfiles de JANUS*")]
    lines.append(t("This bot is running on home:\n`{h}`", "Este bot corre sobre el home:\n`{h}`", h=str(REPO_ROOT)))
    lines.append(t("Active profile: {p}", "Perfil activo: {p}", p=active or t("(none)", "(ninguno)")))
    if data["profiles"]:
        lines.append("")
        lines.append(t("Registered profiles:", "Perfiles registrados:"))
        for name, home in sorted(data["profiles"].items()):
            marker = " ←" if name == active else ""
            lines.append(f"- `{name}`{marker}")
    lines.append("")
    lines.append(t(
        "Switching profiles restarts the assistant, so it is done from the host terminal:\n"
        "`janus profile use <name>` then `janus restart`.",
        "Cambiar de perfil reinicia el asistente, así que se hace desde la terminal del equipo:\n"
        "`janus profile use <nombre>` y después `janus restart`.",
    ))
    await update.effective_message.reply_text("\n".join(lines), parse_mode="Markdown")


async def mcp_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_message:
        return
    try:
        from janus.runtime import mcp_catalog
        from janus.runtime.mcp_registry import MCPRegistry

        registry = MCPRegistry(store_path=paths.mcp_store_path())
        states = mcp_catalog.all_connector_states(registry)
    except Exception as exc:
        await update.effective_message.reply_text(f"MCP error: {exc}")
        return
    labels = {
        "ready": "OK",
        "disabled": t("disabled", "deshabilitado"),
        "needs_credentials": t("needs credentials", "faltan credenciales"),
        "needs_install": t("needs install", "falta instalar"),
        "needs_config": t("needs config", "falta configurar"),
        "available": t("available (not registered)", "disponible (sin registrar)"),
        "unknown": t("not in catalog", "fuera de catálogo"),
    }
    lines = [t("MCP connectors:", "Conectores MCP:")]
    for s in states:
        lines.append(f"- {s['connector_id']}: {labels.get(s['state'], s['state'])}")
    lines.append("")
    lines.append(t("Manage them on the host with: janus mcp status",
                   "Gestiónalos en el equipo con: janus mcp status"))
    await update.effective_message.reply_text("\n".join(lines))


async def model_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_message:
        return

    args = context.args or []
    if not args:
        current = "?"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(f"{AGENT_RUNTIME_URL}/health")
            if response.status_code == 200:
                data = response.json()
                current = f"{data.get('provider', '?')}/{data.get('model', '?')}"
        except Exception:
            pass
        from janus.runtime.model_defaults import PROVIDERS

        available = "\n".join(
            f"- {spec['label']}: " + ", ".join(spec["models"]) for spec in PROVIDERS.values()
        )
        await update.effective_message.reply_text(
            t(
                "Current model: {m}\n\nSwitch with /model <name> (or /pro, /flash).\n{a}",
                "Modelo actual: {m}\n\nCambia con /model <nombre> (o /pro, /flash).\n{a}",
                m=current, a=available,
            )
        )
        return

    target = args[0].strip()
    if target in {"pro", "flash"}:
        preset = get_model_preset(target)
        await switch_model_command(update, context, provider=preset["provider"],
                                   model=preset["model"], label=preset["label"])
        return
    from janus.runtime.model_defaults import PROVIDERS, is_known_provider

    # `/model codex` or `/model codex gpt-5.4` — explicit provider avoids
    # ambiguity when model names overlap across providers.
    if is_known_provider(target):
        provider = target.lower()
        model = args[1].strip() if len(args) > 1 else PROVIDERS[provider]["default_model"]
        await switch_model_command(update, context, provider=provider, model=model, label=model)
        return

    provider = next((key for key, spec in PROVIDERS.items() if target in spec["models"]), "")
    if not provider:
        await update.effective_message.reply_text(
            t("Unknown model '{m}'. Use /model to list options.",
              "Modelo desconocido '{m}'. Usa /model para ver opciones.", m=target)
        )
        return
    await switch_model_command(update, context, provider=provider, model=target, label=target)


async def switch_model_command(update: Update, context: ContextTypes.DEFAULT_TYPE, *, provider: str, model: str, label: str) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.effective_message:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await update.effective_message.reply_text(
            "No puedo cambiar de modelo mientras estoy ejecutando una respuesta. Espera a que termine."
        )
        return

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"{AGENT_RUNTIME_URL}/model",
                json={"user_id": str(chat_id), "provider": provider, "model": model},
            )
            response.raise_for_status()
            data = response.json()
        previous = data.get("previous", {}) if isinstance(data, dict) else {}
        previous_model = str(previous.get("model", "desconocido"))
        await update.effective_message.reply_text(
            f"Modelo cambiado a {label}: `{provider}/{model}`\nAnterior: `{previous_model}`\nAplicado desde la próxima respuesta.",
            parse_mode="Markdown",
        )
    except Exception as exc:
        logger.exception("Unable to switch runtime model chat_id=%s model=%s", chat_id, model)
        await update.effective_message.reply_text(f"No he podido cambiar el modelo: {exc}")


async def pro_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    preset = get_model_preset("pro")
    await switch_model_command(update, context, provider=preset["provider"], model=preset["model"], label=preset["label"])


async def flash_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    preset = get_model_preset("flash")
    await switch_model_command(update, context, provider=preset["provider"], model=preset["model"], label=preset["label"])


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_command(update, context)


async def handle_permission_required(
    chat_id: int,
    bot: Any,
    permission_data: Dict[str, Any],
) -> None:
    scope = str(permission_data.get("tool_name", "unknown")).strip()
    reason = str(permission_data.get("reason", "")).strip()
    command = str(permission_data.get("command", "")).strip()
    risk = str(permission_data.get("risk", "")).strip().lower()

    text_parts = [
        "Permiso requerido",
        "",
        f"Scope: {scope}",
    ]

    if command:
        text_parts.extend(["", f"Command:\n{command}"])

    if risk:
        text_parts.append(f"Risk: {risk}")

    if reason:
        text_parts.extend(["", f"Reason:\n{reason}"])

    text = "\n".join(text_parts)

    keyboard = [
        [
            InlineKeyboardButton("Allow Once", callback_data=f"perm:allow_once:{scope}"),
            InlineKeyboardButton("Allow Always", callback_data=f"perm:allow_always:{scope}"),
        ],
        [
            InlineKeyboardButton("Deny Always", callback_data=f"perm:deny_always:{scope}"),
            InlineKeyboardButton("Cancel", callback_data=f"perm:cancel:{scope}"),
        ],
    ]

    await bot.send_message(
        chat_id=chat_id,
        text=truncate_telegram_text(text),
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def chat_request_loop(
    chat_id: int,
    bot: Any,
    message: str,
    *,
    resumed_after_permission: bool = False,
) -> None:
    sess = get_session(chat_id)
    if sess.get("busy") and not resumed_after_permission:
        await send_runtime_interrupt(chat_id, bot, message)
        return

    user_id = str(chat_id)
    session_id = str(sess["session_id"])

    if not resumed_after_permission:
        sess["last_message"] = message

    sess["busy"] = True
    sess["status"] = "pensando"

    msg = await bot.send_message(chat_id=chat_id, text="Pensando...")
    message_id = msg.message_id

    buffer = ""
    last_edit_text = "Pensando..."
    status_text = "Pensando..."
    stop_streaming = False
    in_chunk_block = False
    history_was_summarized = False
    system_reminder_filter = SystemReminderStreamFilter()

    async def update_message() -> None:
        nonlocal last_edit_text

        while not stop_streaming:
            await asyncio.sleep(1.0)

            display_text = buffer if buffer.strip() else status_text
            if display_text and display_text != last_edit_text:
                display_text, _ = extract_file_markers(display_text)
                if not display_text:
                    display_text = status_text
                await edit_message_model_text(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    text=display_text,
                )
                last_edit_text = display_text

    async def keep_typing() -> None:
        while not stop_streaming:
            try:
                await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            except Exception:
                logger.debug("Unable to send Telegram typing action chat_id=%s", chat_id, exc_info=True)
            await asyncio.sleep(4.0)

    edit_task: asyncio.Task[None] = asyncio.create_task(update_message())
    typing_task: asyncio.Task[None] = asyncio.create_task(keep_typing())

    try:
        async with httpx.AsyncClient(timeout=300.0) as client:
            payload = {
                "message": message,
                "session_id": session_id,
                "user_id": user_id,
                "stream": True,
                "metadata": {
                    "requested_scopes": [],
                    "permission_grants": sorted(list(sess["grants"])),
                    "resumed_after_permission": resumed_after_permission,
                },
            }

            async with client.stream("POST", f"{AGENT_RUNTIME_URL}/chat", json=payload) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    raise RuntimeError(f"Runtime HTTP {response.status_code}: {body.decode(errors='replace')}")

                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue

                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        logger.debug("Ignoring non-JSON stream line: %s", line)
                        continue

                    event_type = event.get("type")

                    if event_type == "chunk":
                        token = str(event.get("token", ""))
                        visible_token = system_reminder_filter.feed(token)

                        if visible_token:
                            status_text = "Escribiendo..."
                            sess["status"] = "escribiendo"
                            if not in_chunk_block:
                                if buffer.strip():
                                    buffer += "\n\n"
                                in_chunk_block = True

                            buffer = append_visible_stream_text(buffer, visible_token)

                    elif event_type == "assistant_with_tools":
                        tools = str(event.get("tools", "")).strip()
                        status_text = "Ejecutando herramientas..."
                        if tools:
                            status_text = f"Ejecutando herramientas: {tools}"
                        sess["status"] = "ejecutando_tools"
                        in_chunk_block = False

                    elif event_type in {"reasoning", "reasoning_full"}:
                        status_text = "Pensando..."
                        sess["status"] = "pensando"

                    elif event_type == "history_summarized":
                        logger.info(
                            "Runtime compacted memory for chat_id=%s session_id=%s",
                            chat_id,
                            session_id,
                        )

                        # UI-only notice. This is never sent back to the runtime,
                        # so it cannot become part of memory or future summaries.
                        if not history_was_summarized:
                            notice = "✅ Historial compactado."
                            buffer += f"\n\n{notice}" if buffer.strip() else notice
                            history_was_summarized = True

                    elif event_type == "error":
                        buffer += f"\n\n[Error] {event.get('message')}: {event.get('detail')}"
                        break

                    elif event_type == "blocked":
                        tool_name = str(event.get("tool_name", "unknown"))
                        buffer += f"\n\n[Blocked] Action blocked by policy for tool scope '{tool_name}'."
                        break

                    elif event_type == "permission_required":
                        sess["status"] = "esperando_permiso"
                        stop_streaming = True
                        edit_task.cancel()
                        typing_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await edit_task
                        with contextlib.suppress(asyncio.CancelledError):
                            await typing_task

                        visible_tail = system_reminder_filter.flush()
                        if visible_tail:
                            buffer = append_visible_stream_text(buffer, visible_tail)

                        if buffer.strip() and buffer != last_edit_text:
                            await edit_message_model_text(
                                bot,
                                chat_id=chat_id,
                                message_id=message_id,
                                text=buffer,
                            )
                            last_edit_text = buffer

                        await handle_permission_required(
                            chat_id,
                            bot,
                            {
                                "tool_name": event.get("tool_name"),
                                "reason": event.get("reason"),
                                "command": event.get("command"),
                                "risk": event.get("risk"),
                            },
                        )
                        return

                    elif event_type == "done":
                        break

    except Exception as exc:
        logger.exception("Telegram chat request failed for chat_id=%s", chat_id)
        buffer += f"\n[Connection Error] {exc}"

    finally:
        stop_streaming = True
        edit_task.cancel()
        typing_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await edit_task
        with contextlib.suppress(asyncio.CancelledError):
            await typing_task

        visible_tail = system_reminder_filter.flush()
        if visible_tail:
            buffer = append_visible_stream_text(buffer, visible_tail)

        cleaned_buffer, marked_files = extract_file_markers(buffer)

        if cleaned_buffer.strip() and cleaned_buffer != last_edit_text:
            await edit_message_model_text(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                text=cleaned_buffer,
            )

        if marked_files:
            if not cleaned_buffer.strip():
                await edit_message_model_text(
                    bot,
                    chat_id=chat_id,
                    message_id=message_id,
                    text="Preparando adjunto...",
                )
            await send_marked_files(bot, chat_id=chat_id, raw_paths=marked_files)

        if not cleaned_buffer.strip() and not marked_files:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception:
                logger.debug(
                    "Unable to delete empty Telegram placeholder message chat_id=%s message_id=%s",
                    chat_id,
                    message_id,
                    exc_info=True,
                )

        sess["busy"] = False
        sess["status"] = "idle"


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_chat or not update.message or not update.message.text:
        return

    await chat_request_loop(update.effective_chat.id, context.bot, update.message.text)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_chat or not update.message or not update.message.photo:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await reply_busy(chat_id, context.bot)
        return

    photo = update.message.photo[-1]
    caption = (update.message.caption or "").strip()

    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"telegram_{ts}.jpg"
    dest_path = PHOTOS_DIR / filename

    try:
        file = await context.bot.get_file(photo.file_id)
        await file.download_to_drive(str(dest_path))

        msg_parts = [incoming_file_marker(dest_path, "image/jpeg")]
        if caption:
            msg_parts.append(caption)

        await chat_request_loop(chat_id, context.bot, " ".join(msg_parts))

    except Exception as exc:
        logger.exception("Error downloading photo for chat_id=%s", chat_id)
        await update.message.reply_text(f"Error al descargar la foto: {exc}")


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    if not update.effective_chat or not update.message:
        return

    voice = update.message.voice or update.message.audio
    if not voice:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await reply_busy(chat_id, context.bot)
        return

    if VOICE_BACKEND == "off" or not voice_transcription_ready():
        if VOICE_BACKEND == "whisper":
            msg = ("Transcripción por Whisper no disponible: instala el extra de voz "
                   "(pip install 'janus-assistant[voice]') y reinicia.")
        else:
            msg = "Transcripción de voz no configurada: añade GEMINI_API_KEY en .env para activarla."
        await update.message.reply_text(msg)
        return

    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    ext = "ogg" if update.message.voice else "mp3"
    mime_type = "audio/ogg" if update.message.voice else "audio/mpeg"

    filename = f"voice_{ts}.{ext}"
    dest_path = VOICE_DIR / filename

    status_msg = None

    try:
        status_msg = await update.message.reply_text("Escuchando...")

        file = await context.bot.get_file(voice.file_id)
        await file.download_to_drive(str(dest_path))

        audio_bytes = dest_path.read_bytes()

        def _transcribe_with_gemini() -> str:
            response = gemini_client.models.generate_content(
                model=SPEECH_TO_TEXT_MODEL,
                contents=[
                    types.Part.from_bytes(
                        data=audio_bytes,
                        mime_type=mime_type,
                    ),
                    (
                        "Transcribe este audio a texto en el mismo idioma en el que se habla. "
                        "Devuelve únicamente la transcripción, sin explicaciones, sin comillas "
                        "y sin formato Markdown."
                    ),
                ],
            )

            return str(response.text or "").strip()

        def _transcribe_with_whisper() -> str:
            model = _load_whisper_model()
            result = model.transcribe(str(dest_path))
            return str(result.get("text", "")).strip()

        transcriber = _transcribe_with_whisper if VOICE_BACKEND == "whisper" else _transcribe_with_gemini
        loop = asyncio.get_running_loop()
        text = await loop.run_in_executor(None, transcriber)

        if not text:
            if status_msg:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=status_msg.message_id,
                    text="No he podido entender el audio o está vacío.",
                )
            return

        if status_msg:
            try:
                await context.bot.delete_message(
                    chat_id=chat_id,
                    message_id=status_msg.message_id,
                )
            except Exception:
                pass

        await chat_request_loop(chat_id, context.bot, text)

    except Exception as exc:
        logger.exception("Error processing voice for chat_id=%s", chat_id)
        await update.message.reply_text(f"Error al procesar el audio: {exc}")

    finally:
        try:
            if dest_path.exists():
                dest_path.unlink()
        except Exception:
            logger.warning("Failed to delete audio file %s", dest_path, exc_info=True)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return
    if not update.effective_chat or not update.message or not update.message.document:
        return

    chat_id = update.effective_chat.id
    if is_chat_busy(chat_id):
        await reply_busy(chat_id, context.bot)
        return

    document = update.message.document
    caption = (update.message.caption or "").strip()
    mime_type = document.mime_type or mimetypes.guess_type(document.file_name or "")[0]

    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_name = safe_telegram_filename(document.file_name, fallback_prefix="telegram_file")
    dest_path = FILES_DIR / f"{ts}_{safe_name}"

    try:
        file = await context.bot.get_file(document.file_id)
        await file.download_to_drive(str(dest_path))

        msg_parts = [incoming_file_marker(dest_path, mime_type)]
        if caption:
            msg_parts.append(caption)

        await chat_request_loop(chat_id, context.bot, " ".join(msg_parts))

    except Exception as exc:
        logger.exception("Error downloading document for chat_id=%s", chat_id)
        await update.message.reply_text(f"Error al descargar el archivo: {exc}")


async def handle_permission_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update):
        return

    query = update.callback_query
    if not query or not update.effective_chat:
        return

    await query.answer()

    data = query.data
    if not data or not data.startswith("perm:"):
        return

    try:
        _, decision, scope = data.split(":", 2)
    except ValueError:
        await query.edit_message_text("Callback de permiso inválido.")
        return

    chat_id = update.effective_chat.id
    user_id = str(chat_id)
    sess = get_session(chat_id)
    last_message = str(sess.get("last_message", "")).strip()

    if decision in {"allow_always", "deny_always"}:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{AGENT_RUNTIME_URL}/permissions/decision",
                    json={
                        "user_id": user_id,
                        "tool_name": scope,
                        "decision": decision,
                    },
                )
                response.raise_for_status()
        except Exception as exc:
            logger.exception(
                "Failed to persist permission decision user_id=%s scope=%s decision=%s",
                user_id,
                scope,
                decision,
            )
            await query.edit_message_text(f"No he podido guardar la decisión de permiso: {exc}")
            return

    if decision == "allow_once":
        if not last_message:
            await query.edit_message_text("No hay ningún mensaje anterior que reanudar.")
            return

        sess["grants"].add(scope)
        await query.edit_message_text(text=f"Permission `{scope}` granted once. Resuming...")

        try:
            await chat_request_loop(
                chat_id,
                context.bot,
                last_message,
                resumed_after_permission=True,
            )
        finally:
            sess["grants"].discard(scope)

        return

    if decision == "allow_always":
        if not last_message:
            await query.edit_message_text(
                f"Permiso `{scope}` concedido, pero no hay mensaje anterior que reanudar.",
                parse_mode="Markdown",
            )
            return

        sess["grants"].add(scope)
        await query.edit_message_text(text=f"Permission `{scope}` granted always. Resuming...")

        await chat_request_loop(
            chat_id,
            context.bot,
            last_message,
            resumed_after_permission=True,
        )
        return

    await query.edit_message_text(text=f"Permission `{scope}` denied or cancelled.")


async def proactive_poller(context: ContextTypes.DEFAULT_TYPE) -> None:
    for chat_id in list(sessions.keys()):
        user_id = str(chat_id)

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.get(
                    f"{AGENT_RUNTIME_URL}/conversation/events",
                    params={
                        "user_id": user_id,
                        "status": "pending",
                        "limit": 10,
                    },
                )

                if resp.status_code != 200:
                    logger.warning(
                        "Event polling failed for chat_id=%s status=%s",
                        chat_id,
                        resp.status_code,
                    )
                    continue

                data = resp.json()
                events = data.get("events", [])

                for event in events:
                    content = str(event.get("content", "") or "")
                    if content:
                        visible_content, marked_files = extract_file_markers(content)
                        if not visible_content.strip() and marked_files:
                            visible_content = "Adjunto:"
                        await context.bot.send_message(
                            chat_id=chat_id,
                            text=render_model_text_as_telegram_html(truncate_telegram_text(visible_content)),
                            parse_mode="HTML",
                        )
                        if marked_files:
                            await send_marked_files(context.bot, chat_id=chat_id, raw_paths=marked_files)

                    event_id = event.get("id")
                    if event_id is not None:
                        await client.post(
                            f"{AGENT_RUNTIME_URL}/conversation/events/{event_id}/seen",
                            json={"user_id": user_id},
                        )

        except Exception:
            logger.exception("Error polling events for chat_id=%s", chat_id)


def main() -> int:
    if not TELEGRAM_BOT_TOKEN:
        print(
            t(
                "Telegram bridge not configured: set TELEGRAM_BOT_TOKEN in {env} "
                "or run 'janus onboard' to configure it.",
                "Puente de Telegram sin configurar: define TELEGRAM_BOT_TOKEN en {env} "
                "o ejecuta 'janus onboard' para configurarlo.",
                env=str(paths.env_file()),
            ),
            file=sys.stderr,
        )
        return 1

    _ensure_media_dirs()
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).concurrent_updates(True).build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("reset", reset_command))
    app.add_handler(CommandHandler("new", new_command))
    app.add_handler(CommandHandler("session", session_command))
    app.add_handler(CommandHandler("show", show_command))
    app.add_handler(CommandHandler("grants", grants_command))
    app.add_handler(CommandHandler("doctor", doctor_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("mcp", mcp_command))
    app.add_handler(CommandHandler("model", model_command))
    app.add_handler(CommandHandler("profile", profile_command))
    app.add_handler(CommandHandler("pro", pro_command))
    app.add_handler(CommandHandler("flash", flash_command))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice))
    app.add_handler(CallbackQueryHandler(handle_permission_callback))

    if app.job_queue:
        app.job_queue.run_repeating(proactive_poller, interval=15, first=5)

    logger.info("Starting JANUS Telegram bridge...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())