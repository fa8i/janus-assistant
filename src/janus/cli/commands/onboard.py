"""JANUS first-run onboarding wizard.

A real product onboarding, comparable in intent to Claude Code/OpenClaw:

1. Profile/home — never silently inherits an existing (personal) config; can
   create a pristine profile and switch to it.
2. Language (EN/ES).
3. LLM provider/model + API key, local Chat Completions endpoint, or demo mode.
4. Telegram bridge (optional) with live token validation.
5. Media models — image analysis (Gemini/GPT/Claude) and voice transcription
   (Gemini cloud or local Whisper), all optional.
6. MCP connectors by category, with install + credentials + auth flows that
   work both on desktops (browser) and on VPS/headless hosts (copyable URLs,
   device codes).
7. Runtime verification, then an actionable finish: open chat, start the
   runtime, Telegram instructions or exit.

Progress is saved per home (onboarding_state.json) so the wizard can be
re-run and resumed. Secrets go to the home's ``.env`` (chmod 600) and are
never echoed or copied into distributable files.
"""

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from janus import paths
from janus.i18n import set_lang, t
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry
from janus.runtime.model_defaults import (
    DEFAULT_AGENT_PROVIDER,
    DEFAULT_VISION_PROVIDER,
    DEFAULT_VOICE_BACKEND,
    PROVIDERS,
    VISION_PROVIDERS,
    VOICE_BACKENDS,
    provider_uses_oauth,
)

from ..api import _base_url, _request_json
from ..config import CONFIG_PATH, _load_config, _save_config
from ..format import COLOR_ASSISTANT, COLOR_DIM, COLOR_ERROR, COLOR_RESET, COLOR_WARN, _print_janus_logo


# ---------------------------------------------------------------------------
# .env helpers (line-preserving, owner-only permissions)
# ---------------------------------------------------------------------------

def read_env_values(env_path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


# Shared .env writer lives in paths (runtime tools reuse it too). Kept as a
# module-level alias so the rest of onboarding keeps calling update_env_file(...).
update_env_file = paths.update_env_file


def ensure_env_file() -> bool:
    """Create .env from the packaged template when missing. True if created."""
    env_path = paths.env_file()
    if env_path.exists():
        return False
    example = paths.env_example_file()
    if example.exists():
        shutil.copyfile(example, env_path)
    else:
        env_path.write_text("", encoding="utf-8")
    paths.harden_secret_file(env_path)
    return True


def _apply_env(updates: Dict[str, str]) -> None:
    """Persist to .env and reflect into this process for later steps."""
    if not updates:
        return
    update_env_file(paths.env_file(), updates)
    for key, value in updates.items():
        os.environ[key] = value


# ---------------------------------------------------------------------------
# Prompt helpers
# ---------------------------------------------------------------------------

def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or default


def _ask_yes_no(prompt: str, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = input(f"{prompt} ({hint}): ").strip().lower()
    if not answer:
        return default
    return answer in {"y", "yes", "s", "si", "sí", "true", "1"}


def _ask_choice(prompt: str, options: List[Tuple[str, str]], default_key: str) -> str:
    print(prompt)
    for idx, (key, label) in enumerate(options, start=1):
        marker = f" {COLOR_DIM}({t('default', 'por defecto')}){COLOR_RESET}" if key == default_key else ""
        print(f"  {idx}. {label}{marker}")
    while True:
        answer = input(f"{t('Choice', 'Elección')}: ").strip()
        if not answer:
            return default_key
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]
        for key, _label in options:
            if answer.lower() == key.lower():
                return key
        print(t("Invalid choice, try again.", "Opción no válida, inténtalo de nuevo."))


TOTAL_STEPS = 7


def _header(step: int, title: str) -> None:
    from ..format import COLOR_MAGENTA

    dots = (
        f"{COLOR_MAGENTA}{'●' * (step - 1)}{COLOR_RESET}"
        f"{COLOR_ASSISTANT}●{COLOR_RESET}"
        f"{COLOR_DIM}{'○' * (TOTAL_STEPS - step)}{COLOR_RESET}"
    )
    print(f"\n{dots}  {COLOR_ASSISTANT}{title}{COLOR_RESET} {COLOR_DIM}({step}/{TOTAL_STEPS}){COLOR_RESET}")
    print(f"{COLOR_DIM}{'─' * 56}{COLOR_RESET}")


def _step_done(summary: str) -> None:
    print(f"{COLOR_ASSISTANT}✓{COLOR_RESET} {summary}")


def _mask_status(present: bool) -> str:
    return t("configured", "configurada") if present else t("not set", "sin definir")


_KEY_PREFIXES = {
    "OPENAI_API_KEY": "sk-",
    "ANTHROPIC_API_KEY": "sk-ant-",
    "DEEPSEEK_API_KEY": "sk-",
    "GEMINI_API_KEY": "AIza",
}


def _sanity_check_key(key_env: str, value: str) -> Optional[str]:
    """Light format validation. Returns a warning message or None."""
    if len(value) < 16:
        return t("that key looks too short", "esa clave parece demasiado corta")
    prefix = _KEY_PREFIXES.get(key_env)
    if prefix and not value.startswith(prefix):
        return t(
            "keys for this provider usually start with '{p}'",
            "las claves de este proveedor suelen empezar por '{p}'",
            p=prefix,
        )
    return None


# ---------------------------------------------------------------------------
# Headless-aware helpers
# ---------------------------------------------------------------------------

_HEADLESS = False


def _offer_url(url: str, *, reason: str = "") -> None:
    """Open a URL on desktops; print a copyable block on headless hosts."""
    if reason:
        print(reason)
    if _HEADLESS:
        print(t("Open this link on any device with a browser:",
                "Abre este enlace en cualquier dispositivo con navegador:"))
        print(f"\n    {url}\n")
    else:
        print(f"    {url}")
        if _ask_yes_no(t("Open it in your browser now?", "¿Abrirlo en tu navegador ahora?"), True):
            try:
                webbrowser.open(url)
            except Exception:
                print(t("Could not open the browser; copy the link manually.",
                        "No pude abrir el navegador; copia el enlace a mano."))


def _run_setup_command(command: str) -> bool:
    """Run a connector's interactive auth command, inheriting the terminal."""
    print(t("Running: {c}", "Ejecutando: {c}", c=command))
    try:
        proc = subprocess.run(command, shell=True, cwd=str(paths.janus_home()))
        return proc.returncode == 0
    except Exception as exc:
        print(f"{COLOR_ERROR}{exc}{COLOR_RESET}")
        return False


# ---------------------------------------------------------------------------
# Progress / resume
# ---------------------------------------------------------------------------

STEP_IDS = ["language", "provider", "telegram", "media", "mcp"]


def _state_path() -> Path:
    return paths.janus_home() / "onboarding_state.json"


def _load_state() -> Dict[str, object]:
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {"completed": []}


def _mark_done(state: Dict[str, object], step: str) -> None:
    completed = state.setdefault("completed", [])
    if isinstance(completed, list) and step not in completed:
        completed.append(step)
    try:
        _state_path().write_text(json.dumps(state, ensure_ascii=True, indent=2), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Verification helpers
# ---------------------------------------------------------------------------

def check_runtime_health(host: str, port: int) -> Optional[dict]:
    try:
        return _request_json("GET", f"{_base_url(host, port)}/health")
    except Exception:
        return None


def port_in_use(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex((host, port)) == 0


def find_free_port(host: str, start: int) -> int:
    for candidate in range(start, start + 50):
        if not port_in_use(host, candidate):
            return candidate
    return start


def start_runtime_background() -> Optional[int]:
    """Start `janus serve` detached (runtime + Telegram bot when configured)."""
    from .serve import start_background

    return start_background()


def wait_for_runtime(host: str, port: int, timeout_seconds: int = 90) -> Optional[dict]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        health = check_runtime_health(host, port)
        if health is not None:
            return health
        time.sleep(2)
    return None


def check_telegram_token(token: str) -> Optional[str]:
    """Validate a bot token against Telegram. Returns bot username or None."""
    url = f"https://api.telegram.org/bot{token}/getMe"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if payload.get("ok"):
            return str(payload.get("result", {}).get("username", "unknown"))
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# Step 1: profile / home
# ---------------------------------------------------------------------------

def _activate_home_for_this_run(home: Path) -> None:
    os.environ["JANUS_HOME"] = str(home)
    paths.reset_cached_paths()


def _create_clean_profile_interactive(default_name: str = "clean") -> None:
    name = _ask(t("Name for the new profile", "Nombre para el nuevo perfil"), default_name)
    home = paths.create_profile(name)
    make_default = _ask_yes_no(
        t("Make '{n}' the default profile for every janus command?",
          "¿Hacer de '{n}' el perfil por defecto para todos los comandos janus?", n=name),
        True,
    )
    if make_default:
        paths.set_active_profile(name)
    _activate_home_for_this_run(home)
    print(t("Using pristine profile '{n}' at {p}", "Usando el perfil virgen '{n}' en {p}", n=name, p=str(home)))
    if not make_default:
        print(COLOR_DIM + t(
            "Only for this run. Re-activate later with: janus profile use {n}",
            "Solo para esta ejecución. Reactívalo luego con: janus profile use {n}", n=name,
        ) + COLOR_RESET)


def _step_profile(args: argparse.Namespace) -> None:
    _header(1, t("Profile & home", "Perfil y home"))
    print(COLOR_DIM + t(
        "Janus keeps everything (keys, data, memory) in a 'home'. Profiles are "
        "independent homes, so a personal setup and a clean one never mix.",
        "Janus guarda todo (claves, datos, memoria) en un 'home'. Los perfiles son "
        "homes independientes: una configuración personal y una limpia nunca se mezclan.",
    ) + COLOR_RESET)

    if getattr(args, "profile", None):
        home = paths.profile_home(args.profile) or paths.create_profile(args.profile)
        paths.set_active_profile(args.profile)
        _activate_home_for_this_run(home)
        print(t("Using profile '{n}' ({p}).", "Usando el perfil '{n}' ({p}).", n=args.profile, p=str(home)))
        return
    if getattr(args, "fresh", False):
        _create_clean_profile_interactive()
        return
    if os.getenv("JANUS_HOME"):
        print(t("JANUS_HOME is set explicitly: {p}", "JANUS_HOME está definido explícitamente: {p}",
                p=str(paths.janus_home())))
        return

    active = paths.active_profile_name()
    if active:
        print(t("Active profile: {n} ({p})", "Perfil activo: {n} ({p})",
                n=active, p=str(paths.janus_home())))
        if not _ask_yes_no(t("Continue with this profile?", "¿Continuar con este perfil?"), True):
            _create_clean_profile_interactive()
        return

    info = paths.detect_existing_config()
    if info["looks_configured"]:
        print(t(
            "An existing configuration was found at {p}\n"
            "({k} env keys set, {c} MCP connectors enabled, databases: {d}).",
            "Se encontró una configuración existente en {p}\n"
            "({k} claves en .env, {c} conectores MCP habilitados, bases de datos: {d}).",
            p=info["home"], k=info["env_keys_set"], c=info["connectors_enabled"],
            d=t("yes", "sí") if info["has_databases"] else "no",
        ))
        choice = _ask_choice(
            t("What do you want to do?", "¿Qué quieres hacer?"),
            [
                ("fresh", t("Create a pristine profile (recommended for new users / tests)",
                            "Crear un perfil virgen (recomendado para usuarios nuevos / pruebas)")),
                ("existing", t("Use this existing configuration", "Usar esta configuración existente")),
                ("quit", t("Exit without changes", "Salir sin cambios")),
            ],
            "fresh",
        )
        if choice == "quit":
            raise SystemExit(0)
        if choice == "fresh":
            _create_clean_profile_interactive()
        else:
            print(t("Keeping the existing configuration.", "Se mantiene la configuración existente."))
    else:
        print(t("This home is pristine: {p}", "Este home está virgen: {p}", p=str(paths.janus_home())))


def _step_mode(args: argparse.Namespace) -> None:
    global _HEADLESS
    mode = getattr(args, "mode", "auto") or "auto"
    detected = paths.is_headless()
    if mode == "auto":
        _HEADLESS = detected
        label = (
            t("VPS/headless (no browser)", "VPS/headless (sin navegador)")
            if detected else t("desktop (browser available)", "escritorio (con navegador)")
        )
        print(COLOR_DIM + t("Environment detected: {e}. Override with --mode local|headless.",
                            "Entorno detectado: {e}. Cambia con --mode local|headless.", e=label) + COLOR_RESET)
    else:
        _HEADLESS = mode == "headless"
        print(COLOR_DIM + t("Environment forced to {m}.", "Entorno forzado a {m}.", m=mode) + COLOR_RESET)


# ---------------------------------------------------------------------------
# Step 2: language
# ---------------------------------------------------------------------------

def _step_language(cfg: dict) -> None:
    _header(2, t("Language", "Idioma"))
    current = str(cfg.get("lang", "")) or "auto"
    choice = _ask_choice(
        t("Language for Janus messages:", "Idioma de los mensajes de Janus:"),
        [("en", "English"), ("es", "Español"), ("auto", t("Auto (system locale)", "Auto (locale del sistema)"))],
        current if current in {"en", "es"} else "auto",
    )
    cfg["lang"] = "" if choice == "auto" else choice
    set_lang(cfg["lang"] or None)
    if cfg["lang"]:
        _apply_env({"JANUS_LANG": cfg["lang"]})
    # Match the agent's personality (SOUL) layer to the chosen language: English
    # by default, Spanish overlay when "es" (auto resolves to the system locale).
    from janus.i18n import get_lang
    paths.apply_prompt_language(paths.janus_home(), cfg["lang"] or get_lang() or "en")
    _step_done(t("Language: {l}", "Idioma: {l}", l={"en": "English", "es": "Español"}.get(choice, "auto")))


# ---------------------------------------------------------------------------
# Step 3: provider/model/key
# ---------------------------------------------------------------------------

def _step_codex_login() -> None:
    """Guide the user through `codex login` (ChatGPT OAuth), headless-friendly."""
    from janus.cli.auth_flows import codex_cli_available, codex_login, codex_logged_in

    print(COLOR_DIM + t(
        "Codex uses your ChatGPT subscription via OAuth — no API key needed. "
        "Janus never sees the token (it lives in ~/.codex/auth.json).",
        "Codex usa tu suscripción de ChatGPT vía OAuth — sin API key. "
        "Janus nunca ve el token (vive en ~/.codex/auth.json).",
    ) + COLOR_RESET)

    if not codex_cli_available():
        print(f"{COLOR_WARN}" + t(
            "The 'codex' CLI is not installed. Install it (e.g. npm install -g @openai/codex), "
            "then run 'codex login' or re-run 'janus onboard'.",
            "El CLI 'codex' no está instalado. Instálalo (p. ej. npm install -g @openai/codex), "
            "y luego ejecuta 'codex login' o repite 'janus onboard'.",
        ) + COLOR_RESET)
        return

    if codex_logged_in():
        if not _ask_yes_no(t("Codex looks already authenticated. Log in again?",
                             "Codex ya parece autenticado. ¿Volver a iniciar sesión?"), False):
            _step_done(t("Codex: already authenticated", "Codex: ya autenticado"))
            return

    if not _ask_yes_no(t("Run 'codex login' now?", "¿Ejecutar 'codex login' ahora?"), True):
        print(COLOR_DIM + t(
            "Skipped. Run 'codex login' in your terminal before chatting.",
            "Omitido. Ejecuta 'codex login' en tu terminal antes de chatear.",
        ) + COLOR_RESET)
        return

    result = codex_login()
    if result.get("ok"):
        if result.get("warning"):
            print(f"{COLOR_WARN}{result['warning']}{COLOR_RESET}")
        _step_done(t("Codex: signed in", "Codex: sesión iniciada"))
    else:
        print(f"{COLOR_ERROR}" + t(
            "Codex login failed: {e}", "Falló el login de Codex: {e}", e=result.get("error", "?"),
        ) + COLOR_RESET)
        print(COLOR_DIM + t(
            "You can retry later with 'codex login' or 'janus onboard'.",
            "Puedes reintentarlo luego con 'codex login' o 'janus onboard'.",
        ) + COLOR_RESET)


def _step_provider_model() -> None:
    _header(3, t("Model provider", "Proveedor de modelo"))
    print(COLOR_DIM + t(
        "Janus talks to an LLM provider through your own API key. "
        "You can also start in demo mode without any key (canned replies, no real AI).",
        "Janus usa un proveedor LLM con tu propia API key. "
        "También puedes empezar en modo demo sin clave (respuestas de prueba, sin IA real).",
    ) + COLOR_RESET)

    env_values = read_env_values(paths.env_file())
    current_provider = (os.getenv("AGENT_PROVIDER") or env_values.get("AGENT_PROVIDER") or DEFAULT_AGENT_PROVIDER).lower()
    options = [(key, spec["label"]) for key, spec in PROVIDERS.items()]
    options.append(("demo", t("Demo mode (no API key)", "Modo demo (sin API key)")))
    provider = _ask_choice(
        t("Select your provider:", "Elige tu proveedor:"),
        options,
        current_provider if current_provider in PROVIDERS else DEFAULT_AGENT_PROVIDER,
    )

    if provider == "demo":
        print(t(
            "Demo mode: the runtime answers with stub responses until you configure a key "
            "(re-run 'janus onboard' any time).",
            "Modo demo: el runtime responde con respuestas de prueba hasta que configures una clave "
            "(repite 'janus onboard' cuando quieras).",
        ))
        _apply_env({"AGENT_RUNTIME_MODE": "stub"})
        _step_done(t("Model: demo mode (no API key)", "Modelo: modo demo (sin API key)"))
        return

    spec = PROVIDERS[provider]

    if spec.get("local"):
        print(COLOR_DIM + t(
            "Use this for a local model server that exposes the Chat Completions API SDK "
            "interface (for example LM Studio, Ollama/Open WebUI-compatible gateways, vLLM, etc.).",
            "Usa esta opción para un servidor local de modelos que exponga la interfaz del "
            "SDK/API de Chat Completions (por ejemplo LM Studio, gateways compatibles de "
            "Ollama/Open WebUI, vLLM, etc.).",
        ) + COLOR_RESET)
        print(COLOR_WARN + t(
            "Local servers must load the model with enough context for Janus' system prompt, "
            "tools and your request. If you see an n_keep >= n_ctx error, raise the server "
            "context length (for example 16k/32k) or reduce enabled tools/prompts.",
            "Los servidores locales deben cargar el modelo con contexto suficiente para el "
            "system prompt de Janus, las tools y tu petición. Si ves un error n_keep >= n_ctx, "
            "aumenta el contexto del servidor (por ejemplo 16k/32k) o reduce tools/prompts activos.",
        ) + COLOR_RESET)
        current_base_url = (
            env_values.get("LOCAL_API_BASE")
            or os.getenv("LOCAL_API_BASE")
            or "http://localhost:1234/v1"
        )
        base_url = _ask(
            t("Chat Completions base URL", "URL base de Chat Completions"),
            current_base_url,
        )
        existing_model = env_values.get("AGENT_MODEL") or os.getenv("AGENT_MODEL") or ""
        current_model = existing_model if current_provider == "local" and existing_model else spec["default_model"]
        model = _ask(
            t("Local model name", "Nombre del modelo local"),
            current_model,
        ).strip() or spec["default_model"]
        updates = {
            "AGENT_PROVIDER": provider,
            "AGENT_MODEL": model,
            "AGENT_RUNTIME_MODE": "agentify",
            "LOCAL_API_BASE": base_url,
        }
        current_local_key = env_values.get("LOCAL_API_KEY") or os.getenv("LOCAL_API_KEY") or ""
        if _ask_yes_no(
            t("Set an optional local API key?", "¿Configurar una API key local opcional?"),
            bool(current_local_key),
        ):
            entered = getpass.getpass(
                t("LOCAL_API_KEY (hidden; empty keeps current): ",
                  "LOCAL_API_KEY (oculta; vacío mantiene la actual): ")
            ).strip()
            if entered:
                updates["LOCAL_API_KEY"] = entered
        _apply_env(updates)
        _step_done(t("Model: {p}/{m}", "Modelo: {p}/{m}", p=spec["label"], m=model))
        return

    current_model = env_values.get("AGENT_MODEL") or os.getenv("AGENT_MODEL") or ""
    default_model = current_model if current_model in spec["models"] else spec["default_model"]
    model = _ask_choice(
        t("Default model for {p}:", "Modelo por defecto para {p}:", p=spec["label"]),
        [(m, m) for m in spec["models"]],
        default_model,
    )
    updates = {"AGENT_PROVIDER": provider, "AGENT_MODEL": model, "AGENT_RUNTIME_MODE": "agentify"}

    # OAuth providers (Codex/ChatGPT) authenticate through their own CLI login
    # instead of an API key stored in .env.
    if provider_uses_oauth(provider):
        _apply_env(updates)
        _step_codex_login()
        _step_done(t("Model: {p}/{m}", "Modelo: {p}/{m}", p=spec["label"], m=model))
        return

    key_env = spec["key_env"]
    present = bool(os.getenv(key_env) or env_values.get(key_env))
    print(f"\n{key_env}: {_mask_status(present)}")
    entered = getpass.getpass(
        t("Enter {k} (hidden; empty keeps current): ", "Introduce {k} (oculto; vacío mantiene la actual): ", k=key_env)
    ).strip()
    if entered:
        warning = _sanity_check_key(key_env, entered)
        if warning:
            print(f"{COLOR_WARN}{t('Heads-up', 'Aviso')}: {warning}.{COLOR_RESET}")
            if not _ask_yes_no(t("Use it anyway?", "¿Usarla igualmente?"), True):
                entered = ""
    if entered:
        updates[key_env] = entered
    elif not present:
        print(f"{COLOR_WARN}" + t(
            "No key set: the runtime will start in demo/stub mode until you add {k} to .env.",
            "Sin clave: el runtime arrancará en modo demo/stub hasta que añadas {k} a .env.",
            k=key_env,
        ) + COLOR_RESET)
    _apply_env(updates)
    _step_done(t("Model: {p}/{m}", "Modelo: {p}/{m}", p=spec["label"], m=model))


# ---------------------------------------------------------------------------
# Step 4: Telegram · Step 5: voice
# ---------------------------------------------------------------------------

def _step_telegram() -> Optional[str]:
    """Returns the bot username when configured+validated, else None."""
    _header(4, "Telegram")
    print(COLOR_DIM + t(
        "Optional: talk to Janus from your phone. You need a bot token from @BotFather "
        "(open Telegram, talk to @BotFather, /newbot).",
        "Opcional: habla con Janus desde el móvil. Necesitas un token de bot de @BotFather "
        "(abre Telegram, habla con @BotFather, /newbot).",
    ) + COLOR_RESET)
    env_values = read_env_values(paths.env_file())
    token_present = bool(
        os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY")
        or env_values.get("TELEGRAM_BOT_TOKEN") or env_values.get("TELEGRAM_API_KEY")
    )
    print(t("Bot token", "Token del bot") + f": {_mask_status(token_present)}")
    if not _ask_yes_no(t("Configure Telegram?", "¿Configurar Telegram?"), token_present):
        _apply_env({"AGENT_TELEGRAM_ENABLED": "false"})
        _step_done(t("Telegram: skipped (re-run janus onboard to enable)",
                     "Telegram: omitido (repite janus onboard para activarlo)"))
        return None

    updates: Dict[str, str] = {"AGENT_TELEGRAM_ENABLED": "true"}
    token = getpass.getpass(
        t("Bot token (hidden; empty keeps current): ", "Token del bot (oculto; vacío mantiene el actual): ")
    ).strip()
    if token:
        updates["TELEGRAM_BOT_TOKEN"] = token
    effective_token = token or os.getenv("TELEGRAM_BOT_TOKEN") or env_values.get("TELEGRAM_BOT_TOKEN") or \
        os.getenv("TELEGRAM_API_KEY") or env_values.get("TELEGRAM_API_KEY") or ""

    allowed_default = env_values.get("TELEGRAM_ALLOWED_USER_ID", "")
    print(COLOR_DIM + t(
        "Your numeric user id restricts the bot to you. To get it: open Telegram, "
        "message @userinfobot and copy the 'Id' number.",
        "Tu id numérico restringe el bot a ti. Para obtenerlo: abre Telegram, "
        "escribe a @userinfobot y copia el número 'Id'.",
    ) + COLOR_RESET)
    allowed = _ask(t("Allowed Telegram user id (recommended)", "Id de usuario permitido (recomendado)"), allowed_default)
    if allowed:
        updates["TELEGRAM_ALLOWED_USER_ID"] = allowed
    _apply_env(updates)

    username = None
    if effective_token:
        print(t("Validating token with Telegram...", "Validando token con Telegram..."))
        username = check_telegram_token(effective_token)
        if username:
            _step_done(f"Telegram: @{username}")
        else:
            print(f"{COLOR_ERROR}[FAIL]{COLOR_RESET} " + t(
                "Telegram rejected the token. Re-check it with @BotFather and re-run this step.",
                "Telegram rechazó el token. Revísalo con @BotFather y repite este paso.",
            ))
    return username


def _have_key(env_name: str) -> bool:
    if not env_name:
        return True
    if os.getenv(env_name):
        return True
    return bool(read_env_values(paths.env_file()).get(env_name))


_PROVIDER_KEY_URLS = {
    "gemini": "https://aistudio.google.com/apikey",
    "openai": "https://platform.openai.com/api-keys",
    "anthropic": "https://console.anthropic.com/settings/keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
}


def _provider_key_url(provider: str) -> str:
    return _PROVIDER_KEY_URLS.get(provider.strip().lower(), "")


def _collect_api_key(env_name: str, url: str) -> None:
    """Ask for an API key only if it is not already present."""
    if not env_name or _have_key(env_name):
        return
    if url:
        _offer_url(url, reason=t("Get the key here:", "Consigue la clave aquí:"))
    value = getpass.getpass(f"{env_name}: ").strip()
    if value:
        _apply_env({env_name: value})


def _step_media() -> None:
    _header(5, t("Media models — image & voice (optional)",
                 "Modelos de medios — imagen y voz (opcional)"))

    # --- Image analysis model -------------------------------------------------
    print(t("Image analysis (used when you send or reference images):",
            "Análisis de imágenes (cuando envías o referencias imágenes):"))
    img_options = [(key, spec["label"]) for key, spec in VISION_PROVIDERS.items()]
    img_options.append(("skip", t("Use the chat model / skip", "Usar el modelo del chat / omitir")))
    img_choice = _ask_choice(
        t("Which image model?", "¿Qué modelo de imágenes?"),
        img_options,
        DEFAULT_VISION_PROVIDER,
    )
    if img_choice != "skip":
        spec = VISION_PROVIDERS[img_choice]
        model = _ask(t("Image model name", "Nombre del modelo de imágenes"), spec["default_model"])
        _apply_env({"AGENT_VISION_PROVIDER": img_choice, "AGENT_VISION_MODEL": model})
        _collect_api_key(spec["key_env"], _provider_key_url(img_choice))
        _step_done(t("Image model: {p}/{m}", "Modelo de imágenes: {p}/{m}", p=img_choice, m=model))
    else:
        print(COLOR_DIM + t("Images will be analyzed with the chat model.",
                            "Las imágenes se analizarán con el modelo del chat.") + COLOR_RESET)

    # --- Voice transcription backend -----------------------------------------
    print("\n" + t("Voice transcription (Telegram voice notes):",
                   "Transcripción de voz (notas de voz de Telegram):"))
    voice_options = [(key, spec["label"]) for key, spec in VOICE_BACKENDS.items()]
    voice_options.append(("off", t("Off", "Desactivada")))
    voice_choice = _ask_choice(
        t("Which voice backend?", "¿Qué backend de voz?"),
        voice_options,
        DEFAULT_VOICE_BACKEND,
    )
    if voice_choice == "off":
        _apply_env({"AGENT_VOICE_BACKEND": "off"})
        print(COLOR_DIM + t("Voice stays off; everything else works normally.",
                            "La voz queda desactivada; todo lo demás funciona igual.") + COLOR_RESET)
        return

    spec = VOICE_BACKENDS[voice_choice]
    updates = {"AGENT_VOICE_BACKEND": voice_choice}
    if spec.get("local"):
        warning = t(spec.get("warning_en", ""), spec.get("warning_es", ""))
        print(COLOR_WARN + "⚠ " + warning + COLOR_RESET)
        model = _ask(t("Whisper model size", "Tamaño del modelo Whisper"), spec["default_model"])
        updates["AGENT_WHISPER_MODEL"] = model
        print(COLOR_DIM + t("Install the local engine with: pip install 'janus-assistant[voice]'",
                            "Instala el motor local con: pip install 'janus-assistant[voice]'") + COLOR_RESET)
        _apply_env(updates)
        _step_done(t("Voice: Whisper ({m}, local)", "Voz: Whisper ({m}, local)", m=model))
    else:
        if voice_choice == "gemini":
            updates["TELEGRAM_SPEECH_TO_TEXT_MODEL"] = spec["default_model"]
        _apply_env(updates)
        _collect_api_key(spec.get("key_env", ""), "https://aistudio.google.com/apikey")
        _step_done(t("Voice: {l}", "Voz: {l}", l=spec["label"]))


# ---------------------------------------------------------------------------
# Step 6: MCP connectors
# ---------------------------------------------------------------------------

def _print_setup_steps(auth: dict) -> None:
    from janus.i18n import get_lang

    steps = auth.get(f"setup_steps_{get_lang()}") or auth.get("setup_steps_en") or []
    if not steps:
        return
    print(t("One-time setup guide:", "Guía de configuración (una sola vez):"))
    for idx, step in enumerate(steps, start=1):
        print(f"  {idx}. {step}")


def _find_oauth_client_jsons() -> List[Path]:
    """Look for freshly downloaded Google OAuth client JSONs in common dirs."""
    candidates: List[Path] = []
    for dirname in ("Descargas", "Downloads", "Documentos", "Documents", "Desktop", "Escritorio", ""):
        directory = Path.home() / dirname if dirname else Path.home()
        if not directory.is_dir():
            continue
        for pattern in ("client_secret*.json", "gcp-oauth*.json"):
            candidates.extend(directory.glob(pattern))
    return sorted(set(candidates), key=lambda p: p.stat().st_mtime, reverse=True)[:5]


def _resolve_user_path(raw: str) -> Optional[Path]:
    """Resolve a user-typed path, forgiving common typos (missing leading /)."""
    candidate = Path(raw).expanduser()
    if candidate.exists():
        return candidate
    if not raw.startswith(("/", "~", ".")):
        for prefix in ("/", str(Path.home()) + "/"):
            fixed = Path(prefix + raw)
            if fixed.exists():
                return fixed
    return None


def _apply_env_from_keys(auth: dict) -> None:
    """Point connector env vars at the OAuth artifacts the flow manages."""
    mapping = auth.get("env_from_keys") or {}
    updates = {name: str(Path(raw).expanduser()) for name, raw in mapping.items()}
    _apply_env(updates)


def _oauth_keys_flow(auth: dict) -> bool:
    """Ensure the Google OAuth client JSON is in place. True when present.

    Shared by Gmail / Google Calendar / Google Drive: finds downloaded
    ``client_secret*.json`` files, copies the chosen one to the connector's
    ``keys_path`` and exports any ``env_from_keys`` variables.
    """
    keys_path = Path(auth.get("keys_path", "~/.gmail-mcp/gcp-oauth.keys.json")).expanduser()
    if keys_path.exists():
        _apply_env_from_keys(auth)
        return True

    # Reuse a JSON already placed by a sibling Google connector.
    for other in ("~/.gmail-mcp/gcp-oauth.keys.json",
                  "~/.google-calendar-mcp/gcp-oauth.keys.json",
                  "~/.gdrive-mcp/gcp-oauth.keys.json"):
        existing = Path(other).expanduser()
        if existing.exists() and existing != keys_path:
            if _ask_yes_no(
                t("Reuse the Google OAuth client JSON from {p}?",
                  "¿Reutilizar el JSON del cliente OAuth de Google de {p}?", p=str(existing)),
                True,
            ):
                keys_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(existing, keys_path)
                paths.harden_secret_file(keys_path)
                _apply_env_from_keys(auth)
                return True
            break

    _print_setup_steps(auth)
    if auth.get("url"):
        _offer_url(auth["url"])

    found = _find_oauth_client_jsons()
    if found:
        print(t("Found OAuth client JSON file(s):", "He encontrado fichero(s) JSON de cliente OAuth:"))
        for idx, path in enumerate(found, start=1):
            print(f"  {idx}. {path}")

    for _attempt in range(3):
        raw = _ask(
            t("Path or number of the OAuth client JSON (empty to skip)",
              "Ruta o número del JSON del cliente OAuth (vacío para omitir)"),
            "1" if found else "",
        ).strip()
        if not raw:
            print(COLOR_WARN + t(
                "Skipped: place the file at {p} and re-run this step later.",
                "Omitido: deja el fichero en {p} y repite este paso más tarde.",
                p=str(keys_path),
            ) + COLOR_RESET)
            return False
        if raw.isdigit() and found and 1 <= int(raw) <= len(found):
            source: Optional[Path] = found[int(raw) - 1]
        else:
            source = _resolve_user_path(raw)
        if source is None:
            print(f"{COLOR_ERROR}" + t(
                "File not found: {p} — check the path and try again.",
                "Fichero no encontrado: {p} — revisa la ruta e inténtalo de nuevo.",
                p=raw,
            ) + COLOR_RESET)
            continue
        keys_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, keys_path)
        paths.harden_secret_file(keys_path)
        _apply_env_from_keys(auth)
        print(t("Copied to {p}.", "Copiado a {p}.", p=str(keys_path)))
        return True
    return False


def _microsoft_device_login(spec: dict) -> None:
    """Run the built-in Microsoft device-code flow and store the refresh token."""
    from ..auth_flows import microsoft_device_flow

    client_id = os.getenv("OUTLOOK_CLIENT_ID", "").strip()
    if not client_id:
        return
    tenant = os.getenv("OUTLOOK_TENANT_ID", "").strip() or "common"
    print(t(
        "Signing in to Microsoft with a device code (works on VPS/headless)...",
        "Iniciando sesión en Microsoft con código de dispositivo (funciona en VPS/headless)...",
    ))
    try:
        result = microsoft_device_flow(client_id, tenant)
    except KeyboardInterrupt:
        print("\n" + t("Login cancelled.", "Login cancelado."))
        return
    if result.get("ok"):
        _apply_env({"OUTLOOK_REFRESH_TOKEN": str(result["refresh_token"])})
        print(f"{COLOR_ASSISTANT}[OK]{COLOR_RESET} " + t(
            "Refresh token saved to .env (never displayed).",
            "Refresh token guardado en .env (nunca se muestra).",
        ))
    else:
        print(f"{COLOR_ERROR}[FAIL]{COLOR_RESET} {result.get('error', '')}")
        print(COLOR_DIM + t(
            "Check the Azure app: 'Allow public client flows' must be YES and the Graph "
            "delegated permissions added. Then re-run: janus onboard",
            "Revisa la app de Azure: 'Permitir flujos de cliente público' debe estar en SÍ y los "
            "permisos delegados de Graph añadidos. Después repite: janus onboard",
        ) + COLOR_RESET)


def _configure_connector(cid: str, registry: MCPRegistry) -> None:
    spec = mcp_catalog.CATALOG.get(cid)
    if not spec:
        return
    print(f"\n{COLOR_ASSISTANT}{spec['name']}{COLOR_RESET} — {mcp_catalog.catalog_description(cid)}")
    auth = spec.get("auth", {"type": "none"})
    if auth.get("type", "none") != "none":
        print(f"{COLOR_DIM}{t('auth', 'auth')}: {mcp_catalog.auth_summary(cid)}{COLOR_RESET}")
    flow_provided = set(auth.get("flow_provided", []))

    # 0) one-time provider setup guide (Azure / Google Cloud), shown before
    # asking for anything, so the user knows where values come from.
    if auth.get("setup_steps_en") and not all(
        os.getenv(item["name"]) for item in spec.get("env", []) if item.get("required")
    ):
        if auth.get("type") != "oauth_local":  # gmail prints them inside its keys flow
            _print_setup_steps(auth)
            if auth.get("url"):
                _offer_url(auth["url"])

    # 1) credentials in .env (vars obtained by an auth flow are skipped here)
    for item in spec.get("env", []):
        name = item["name"]
        if name in flow_provided or os.getenv(name):
            continue
        hint = item.get("hint", "")
        if auth.get("url") and item.get("secret") and not auth.get("setup_steps_en"):
            _offer_url(auth["url"], reason=t("Get the credential here:", "Consigue la credencial aquí:"))
        label = f"{name}" + (f" ({hint})" if hint else "")
        # A non-secret var can ship a default (e.g. the iCloud CalDAV URL) so the
        # user just presses Enter to accept it.
        default = "" if item.get("secret") else item.get("default", "")
        value = getpass.getpass(label + ": ").strip() if item.get("secret") else _ask(label, default)
        if value:
            _apply_env({name: value})
        elif item.get("required"):
            print(COLOR_WARN + t(
                "Left empty: '{id}' will stay as needs_credentials until you set {n} in .env.",
                "Vacío: '{id}' quedará como needs_credentials hasta que definas {n} en .env.",
                id=cid, n=name,
            ) + COLOR_RESET)

    # 2) install
    if not mcp_catalog.is_installed(cid, registry):
        install = spec.get("install")
        pkg = install["package"] if install else spec.get("command", "")
        if _ask_yes_no(
            t("Install {p} (isolated)?", "¿Instalar {p} (aislado)?", p=pkg), True
        ):
            result = mcp_catalog.install_catalog_package(cid)
            if not result.get("ok") and not result.get("skipped"):
                print(f"{COLOR_ERROR}{t('Install failed', 'Instalación fallida')}: {result.get('error', '')}{COLOR_RESET}")
                tail = result.get("stderr_tail", "")
                if tail:
                    print(COLOR_DIM + tail[-800:] + COLOR_RESET)
                return

    # 3) auth flows
    notes = t(auth.get("notes_en", ""), auth.get("notes_es", ""))
    if auth.get("type") == "oauth_local":
        keys_ready = True
        if auth.get("keys_path"):
            keys_ready = _oauth_keys_flow(auth)
        artifact = mcp_catalog.auth_artifact_present(cid)
        # artifact: False = pending, None = not verifiable (offer auth anyway)
        if keys_ready and artifact is not True:
            if _HEADLESS:
                artifact_dir = str(Path(auth.get("check_path", "~")).expanduser().parent)
                setup_cmd = auth.get("setup_command", "") or "<auth command>"
                user = os.getenv("USER", "user")
                print(COLOR_WARN + t(
                    "This host has no browser, so the one-time authorization needs your computer.",
                    "Este host no tiene navegador, así que la autorización (una sola vez) necesita tu ordenador.",
                ) + COLOR_RESET)
                print(t(
                    "  A) Authorize on your computer and copy the result here:\n"
                    "     (on your computer)  {cmd}\n"
                    "     (on your computer)  scp -r {dir} {user}@<this-server>:~/",
                    "  A) Autoriza en tu ordenador y copia el resultado aquí:\n"
                    "     (en tu ordenador)  {cmd}\n"
                    "     (en tu ordenador)  scp -r {dir} {user}@<este-servidor>:~/",
                    cmd=setup_cmd, dir=artifact_dir, user=user,
                ))
                callback_port = auth.get("callback_port")
                if callback_port:
                    # Only flows with a FIXED callback port can be tunneled.
                    print(t(
                        "  B) Do it all on this server through an SSH tunnel:\n"
                        "     (from your computer)  ssh -L {p}:localhost:{p} {user}@<this-server>\n"
                        "     (in that session)     {cmd}\n"
                        "     then open the printed URL in YOUR browser (the callback tunnels back here).",
                        "  B) Hazlo todo en este servidor con un túnel SSH:\n"
                        "     (desde tu ordenador)  ssh -L {p}:localhost:{p} {user}@<este-servidor>\n"
                        "     (en esa sesión)       {cmd}\n"
                        "     y abre la URL que imprima en TU navegador (el callback vuelve por el túnel).",
                        p=callback_port, cmd=setup_cmd, user=user,
                    ))
                print(COLOR_DIM + t(
                    "When the file exists at {a}, finish with: janus mcp test {id} && janus mcp enable {id}",
                    "Cuando exista el fichero en {a}, termina con: janus mcp test {id} && janus mcp enable {id}",
                    a=auth.get("check_path", "~"), id=cid,
                ) + COLOR_RESET)
            elif auth.get("setup_command"):
                for _attempt in range(2):
                    if not _ask_yes_no(
                        t("Run the authentication now? ({c})", "¿Ejecutar la autenticación ahora? ({c})",
                          c=auth["setup_command"]),
                        True,
                    ):
                        break
                    _run_setup_command(auth["setup_command"])
                    if mcp_catalog.auth_artifact_present(cid) is not False:
                        print(f"{COLOR_ASSISTANT}[OK]{COLOR_RESET} " + t(
                            "Authentication completed.", "Autenticación completada."))
                        break
                    troubleshoot = t(auth.get("troubleshoot_en", ""), auth.get("troubleshoot_es", ""))
                    print(f"{COLOR_WARN}" + t(
                        "The authentication did not complete.", "La autenticación no se completó.",
                    ) + COLOR_RESET)
                    if troubleshoot:
                        print(f"{COLOR_WARN}{troubleshoot}{COLOR_RESET}")
            elif auth.get("url"):
                if notes:
                    print(notes)
                _offer_url(auth["url"])
    elif auth.get("type") == "oauth_device":
        if auth.get("device_flow") == "microsoft" and flow_provided and not all(
            os.getenv(name) for name in flow_provided
        ):
            if _ask_yes_no(
                t("Sign in with Microsoft now (device code)?",
                  "¿Iniciar sesión con Microsoft ahora (código de dispositivo)?"),
                True,
            ):
                _microsoft_device_login(spec)
        elif notes:
            print(COLOR_DIM + notes + COLOR_RESET)

    # 4) register (refreshing stale configs from the catalog template)
    fresh_config = mcp_catalog.build_default_config(cid)
    needs_upsert = True
    try:
        record = registry.get(cid)
        if spec["kind"] == "sse":
            # keep a user-configured URL
            current_url = str(record.config.get("url", "")).strip()
            if current_url and "example.invalid" not in current_url:
                fresh_config["url"] = current_url
        needs_upsert = (
            record.config.get("command") != fresh_config.get("command")
            or record.config.get("args") != fresh_config.get("args")
            or record.config.get("url") != fresh_config.get("url")
        )
    except KeyError:
        pass
    if spec["kind"] == "sse":
        url = _ask(
            t("MCP endpoint URL", "URL del endpoint MCP"),
            str(fresh_config.get("url", "")),
        ).strip()
        if url:
            fresh_config["url"] = url
            needs_upsert = True
    if needs_upsert:
        registry.upsert(
            connector_id=cid,
            kind=spec["kind"],
            description=spec["name"] + " — " + mcp_catalog.catalog_description(cid),
            config=fresh_config,
        )

    # 5) enable + probe only when there is nothing pending; otherwise leave it
    # registered with clear next steps instead of a noisy failed probe.
    state = mcp_catalog.connector_state(cid, registry)
    blockers = []
    if state["missing_env"]:
        blockers.append(t("set {v} in .env", "define {v} en .env", v=", ".join(state["missing_env"])))
    if state["authenticated"] is False:
        blockers.append(t("complete the authentication (janus mcp info {id})",
                          "completa la autenticación (janus mcp info {id})", id=cid))
    if not state["command_ok"]:
        if spec["kind"] == "sse":
            blockers.append(t("configure a real URL", "configura una URL real"))
        else:
            blockers.append(t("install it (janus mcp install {id})",
                              "instálalo (janus mcp install {id})", id=cid))
    if blockers:
        print(f"{COLOR_WARN}[{t('PENDING', 'PENDIENTE')}]{COLOR_RESET} {cid}: " + "; ".join(blockers))
        print(COLOR_DIM + t("Registered but left disabled; finish with: janus mcp test {id} && janus mcp enable {id}",
                            "Registrado pero deshabilitado; termina con: janus mcp test {id} && janus mcp enable {id}",
                            id=cid) + COLOR_RESET)
        registry.disable(cid)
        return

    registry.enable(cid)
    print(COLOR_DIM + t(
        "Testing '{id}' (tools/list) — this can take up to a minute...",
        "Probando '{id}' (tools/list) — puede tardar hasta un minuto...", id=cid,
    ) + COLOR_RESET, flush=True)
    result = registry.probe(connector_id=cid, sandbox_dir=paths.sandbox_dir())
    if result.get("ok"):
        tools = (result.get("result") or {}).get("tools", [])
        print(f"{COLOR_ASSISTANT}[OK]{COLOR_RESET} {cid}: " + t("{n} tools available", "{n} tools disponibles", n=len(tools)))
    else:
        print(f"{COLOR_WARN}[WARN]{COLOR_RESET} {cid}: {str(result.get('error', ''))[:160]}")
        stderr_tail = str(result.get("stderr", "")).strip()
        if stderr_tail:
            print(COLOR_DIM + stderr_tail[-400:] + COLOR_RESET)
        print(COLOR_DIM + t("Diagnose later with: janus mcp test {id}",
                            "Diagnostica luego con: janus mcp test {id}", id=cid) + COLOR_RESET)


def configure_connector_interactive(connector_id: str, *, headless: Optional[bool] = None) -> int:
    """Run the full guided setup for one connector outside the wizard.

    This is what `janus mcp setup <id>` calls: same flow as onboarding step 6
    (setup guide, credentials, install, OAuth/device auth, register, enable,
    probe), usable at any time after installation.
    """
    global _HEADLESS
    _HEADLESS = paths.is_headless() if headless is None else headless

    if connector_id not in mcp_catalog.CATALOG:
        print(t(
            "'{id}' is not in the catalog. See available ids with: janus mcp status",
            "'{id}' no está en el catálogo. Mira los ids disponibles con: janus mcp status",
            id=connector_id,
        ))
        return 1
    if not sys.stdin.isatty():
        print(t("mcp setup is interactive; run it from a terminal.",
                "mcp setup es interactivo; ejecútalo desde una terminal."), file=sys.stderr)
        return 1

    registry = MCPRegistry(store_path=paths.mcp_store_path())
    _configure_connector(connector_id, registry)
    state = mcp_catalog.connector_state(connector_id, registry)
    print(COLOR_DIM + t("Final state: {s}", "Estado final: {s}", s=state["state"]) + COLOR_RESET)
    return 0 if state["state"] in {"ready", "disabled"} else 2


def _step_mcp() -> None:
    _header(6, t("MCP connectors", "Conectores MCP"))
    print(COLOR_DIM + t(
        "MCPs give Janus extra capabilities. Everything is optional and nothing is "
        "installed without asking; pending ones stay visible in 'janus mcp status'.",
        "Los MCPs dan capacidades extra a Janus. Todo es opcional y nada se instala "
        "sin preguntar; los pendientes quedan visibles en 'janus mcp status'.",
    ) + COLOR_RESET)

    registry = MCPRegistry(store_path=paths.mcp_store_path())
    states = {s["connector_id"]: s for s in mcp_catalog.all_connector_states(registry)}

    print("\n" + t("Recommended to start with:", "Recomendados para empezar:"))
    by_cat: Dict[str, List[str]] = {}
    for cid, s in states.items():
        if s["in_catalog"]:
            by_cat.setdefault(s["category"], []).append(cid)
    for category in mcp_catalog.CATEGORIES:
        ids = by_cat.get(category, [])
        if not ids:
            continue
        rendered = []
        for cid in ids:
            s = states[cid]
            star = "*" if s["recommended"] else ""
            mark = "✓" if s["state"] == "ready" else ""
            rendered.append(f"{cid}{star}{mark}")
        print(f"  {mcp_catalog.category_label(category):<28} {', '.join(rendered)}")
    print(COLOR_DIM + t("(* recommended · ✓ already ready)", "(* recomendado · ✓ ya listo)") + COLOR_RESET)

    selection = _ask(
        t("Connectors to set up now (comma separated ids, empty to skip)",
          "Conectores a configurar ahora (ids separados por coma, vacío para omitir)"),
        "",
    )
    if not selection.strip():
        print(COLOR_DIM + t("Skipped. Configure them anytime: janus mcp status",
                            "Omitido. Configúralos cuando quieras: janus mcp status") + COLOR_RESET)
        return
    for raw in selection.split(","):
        cid = raw.strip().rstrip("*✓")
        if not cid:
            continue
        if cid not in mcp_catalog.CATALOG:
            print(t("'{id}' is not in the catalog; skipping.", "'{id}' no está en el catálogo; lo salto.", id=cid))
            continue
        _configure_connector(cid, registry)


# ---------------------------------------------------------------------------
# Step 7: runtime + finish
# ---------------------------------------------------------------------------

def _step_runtime(args: argparse.Namespace, cfg: dict) -> Optional[dict]:
    _header(7, t("Runtime check", "Verificación del runtime"))
    host = str(getattr(args, "host", None) or cfg.get("host", "127.0.0.1"))
    port = int(
        getattr(args, "port", None)
        or os.getenv("AGENT_RUNTIME_PORT")
        or cfg.get("port", 8787)
    )

    health = check_runtime_health(host, port)
    if health is None and port_in_use(host, port):
        # Something else owns the port without answering /health (another
        # Janus profile's runtime, a stale process, a different app).
        free = find_free_port(host, port + 1)
        print(COLOR_WARN + t(
            "Port {p} is already taken by another process that does not answer /health "
            "(maybe another Janus profile or a stale runtime).",
            "El puerto {p} ya está ocupado por otro proceso que no responde a /health "
            "(quizá otro perfil de Janus o un runtime colgado).",
            p=port,
        ) + COLOR_RESET)
        if _ask_yes_no(
            t("Use free port {f} for this profile instead?", "¿Usar el puerto libre {f} para este perfil?", f=free),
            True,
        ):
            port = free
            _apply_env({"AGENT_RUNTIME_PORT": str(port)})
        else:
            print(COLOR_DIM + t(
                "Keeping {p}: free it (e.g. kill the stale process) and re-run this step.",
                "Se mantiene {p}: libéralo (p.ej. mata el proceso colgado) y repite este paso.",
                p=port,
            ) + COLOR_RESET)
    cfg["host"], cfg["port"] = host, port

    if health is None and _ask_yes_no(
        t("Runtime is not running. Start it now?", "El runtime no está en marcha. ¿Arrancarlo ahora?"), True
    ):
        if start_runtime_background() is not None:
            print(t("Waiting for the runtime to come up...", "Esperando a que el runtime arranque..."))
            health = wait_for_runtime(host, port)
    if health is not None:
        mode = health.get("mode", "unknown")
        print(f"{COLOR_ASSISTANT}[OK]{COLOR_RESET} runtime {host}:{port} — mode={mode} "
              f"{health.get('provider', '?')}/{health.get('model', '?')}")
        if mode == "stub":
            print(f"{COLOR_WARN}" + t(
                "Demo/stub mode: add your provider API key to .env and restart to chat with a real model.",
                "Modo demo/stub: añade tu API key a .env y reinicia para hablar con un modelo real.",
            ) + COLOR_RESET)
    else:
        print(f"{COLOR_ERROR}[FAIL]{COLOR_RESET} " + t(
            "runtime not reachable. Check {log} and start it manually with: janus serve",
            "el runtime no responde. Revisa {log} y arráncalo a mano con: janus serve",
            log=str(paths.logs_dir() / "runtime.log"),
        ))
    return health


def _final_summary(health: Optional[dict], bot_username: Optional[str]) -> None:
    print(f"\n{COLOR_ASSISTANT}{'─' * 56}{COLOR_RESET}")
    print(t("Onboarding complete.", "Onboarding completado."))
    ready: List[str] = []
    pending: List[str] = []

    if health is not None and health.get("mode") == "agentify":
        ready.append(t("Runtime with {p}/{m}", "Runtime con {p}/{m}",
                       p=health.get("provider", "?"), m=health.get("model", "?")))
    elif health is not None:
        pending.append(t("Provider API key (runtime in demo mode)",
                         "API key del proveedor (runtime en modo demo)"))
    else:
        pending.append(t("Runtime not running — janus serve", "Runtime parado — janus serve"))

    token_set = bool(os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY"))
    if bot_username:
        ready.append(f"Telegram (@{bot_username})")
    elif token_set and os.getenv("AGENT_TELEGRAM_ENABLED", "true") != "false":
        pending.append(t("Telegram token validation — janus telegram doctor",
                         "Validación del token de Telegram — janus telegram doctor"))
    else:
        pending.append(t("Telegram (optional) — janus onboard", "Telegram (opcional) — janus onboard"))

    try:
        registry = MCPRegistry(store_path=paths.mcp_store_path())
        states = mcp_catalog.all_connector_states(registry)
        n_ready = sum(1 for s in states if s["state"] == "ready")
        n_pending = sum(1 for s in states if s["state"] not in {"ready", "available"})
        if n_ready:
            ready.append(t("{n} MCP connectors", "{n} conectores MCP", n=n_ready))
        if n_pending:
            pending.append(t("{n} MCP connectors — janus mcp status",
                             "{n} conectores MCP — janus mcp status", n=n_pending))
    except Exception:
        pass

    if ready:
        print("\n" + t("Ready:", "Listo:"))
        for item in ready:
            print(f"  {COLOR_ASSISTANT}✓{COLOR_RESET} {item}")
    if pending:
        print("\n" + t("Pending:", "Pendiente:"))
        for item in pending:
            print(f"  {COLOR_WARN}•{COLOR_RESET} {item}")


def _repl_namespace(args: argparse.Namespace, cfg: dict) -> argparse.Namespace:
    return argparse.Namespace(
        host=cfg.get("host", "127.0.0.1"),
        port=int(cfg.get("port", 8787)),
        user_id=str(cfg.get("user_id", "cli_user")),
        session_id=str(cfg.get("session_id", "cli_session")),
        stream=True,
        no_stream=False,
        scope=[],
        auto_approve=False,
        no_banner=False,
    )


def _finish_menu(args: argparse.Namespace, cfg: dict, health: Optional[dict], bot_username: Optional[str]) -> int:
    options = [("chat", t("Open chat now (REPL)", "Abrir el chat ahora (REPL)"))]
    if health is None:
        options.append(("serve", t("Start the runtime in the background", "Arrancar el runtime en segundo plano")))
    if bot_username:
        options.append(("telegram", t("Show how to start talking on Telegram", "Ver cómo empezar a hablar por Telegram")))
    options.append(("status", t("Show full status", "Ver estado completo")))
    options.append(("exit", t("Exit", "Salir")))

    choice = _ask_choice("\n" + t("What do you want to do now?", "¿Qué quieres hacer ahora?"), options, "chat")

    if choice == "chat":
        if check_runtime_health(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 8787))) is None:
            print(t("Starting the runtime first...", "Arrancando primero el runtime..."))
            start_runtime_background()
            if wait_for_runtime(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 8787))) is None:
                print(t("Runtime did not come up; see logs and run: janus serve",
                        "El runtime no arrancó; mira los logs y ejecuta: janus serve"))
                return 1
        from .chat import cmd_repl

        return cmd_repl(_repl_namespace(args, cfg))
    if choice == "serve":
        start_runtime_background()
        if wait_for_runtime(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 8787))) is not None:
            print(t("Runtime is up. Talk to it with: janus repl", "Runtime activo. Háblale con: janus repl"))
        return 0
    if choice == "telegram":
        print(t(
            "1. Make sure the runtime+bot are running: janus serve\n"
            "2. Open https://t.me/{u} on your phone\n"
            "3. Send /start — that's it.",
            "1. Asegúrate de que runtime+bot están en marcha: janus serve\n"
            "2. Abre https://t.me/{u} en tu móvil\n"
            "3. Envía /start — listo.",
            u=bot_username or "<your-bot>",
        ))
        return 0
    if choice == "status":
        from .status import cmd_status

        return cmd_status(_repl_namespace(args, cfg))
    return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def cmd_onboard(args: argparse.Namespace) -> int:
    if not sys.stdin.isatty():
        print(t("onboard is interactive; run it from a terminal.",
                "onboard es interactivo; ejecútalo desde una terminal."), file=sys.stderr)
        return 1

    _print_janus_logo()
    print(f"{COLOR_DIM}JANUS — " + t("your personal assistant", "tu asistente personal") + f"{COLOR_RESET}\n")
    print(t(
        "Janus is a local AI assistant: a runtime on your machine, a terminal CLI "
        "and an optional Telegram bridge. This wizard sets everything up step by "
        "step; you can skip anything and re-run it later — progress is saved.",
        "Janus es un asistente de IA local: un runtime en tu máquina, una CLI de terminal "
        "y un puente opcional de Telegram. Este asistente lo configura todo paso a paso; "
        "puedes saltarte lo que quieras y repetirlo más tarde — el progreso se guarda.",
    ))

    _step_profile(args)
    _step_mode(args)
    print(COLOR_DIM + f"JANUS_HOME: {paths.janus_home()}" + COLOR_RESET)
    if ensure_env_file():
        print(t("Created {p} from template.", "Creado {p} desde plantilla.", p=str(paths.env_file())))
    else:
        paths.harden_secret_file(paths.env_file())

    state = _load_state()
    completed = [s for s in state.get("completed", []) if isinstance(s, str)]
    resume = False
    if completed and len(completed) < len(STEP_IDS):
        resume = _ask_yes_no(
            t("A previous onboarding got to '{s}'. Resume from there (instead of redoing everything)?",
              "Un onboarding anterior llegó hasta '{s}'. ¿Continuar desde ahí (en vez de repetirlo todo)?",
              s=completed[-1]),
            True,
        )
    elif completed and len(completed) >= len(STEP_IDS):
        if not _ask_yes_no(
            t("Onboarding was already completed here. Run it again?",
              "El onboarding ya se completó aquí. ¿Ejecutarlo de nuevo?"),
            True,
        ):
            return 0
        completed = []
        state["completed"] = []

    cfg = _load_config()

    def should_run(step: str) -> bool:
        return not (resume and step in completed)

    if should_run("language"):
        _step_language(cfg)
        _mark_done(state, "language")
    else:
        set_lang(str(cfg.get("lang", "")) or None)

    if should_run("provider"):
        _step_provider_model()
        _mark_done(state, "provider")

    bot_username: Optional[str] = None
    if should_run("telegram"):
        bot_username = _step_telegram()
        _mark_done(state, "telegram")

    if should_run("media"):
        _step_media()
        _mark_done(state, "media")

    if should_run("mcp"):
        _step_mcp()
        _mark_done(state, "mcp")

    health = _step_runtime(args, cfg)
    _save_config(cfg)
    print(COLOR_DIM + t("CLI config saved to {p}.", "Config de la CLI guardada en {p}.",
                        p=str(CONFIG_PATH)) + COLOR_RESET)
    _final_summary(health, bot_username)
    return _finish_menu(args, cfg, health, bot_username)
