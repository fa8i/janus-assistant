"""`janus status` — one-screen overview of the whole installation."""

import argparse
import os

from janus import paths
from janus.i18n import get_lang, t
from janus.runtime import mcp_catalog
from janus.runtime.mcp_registry import MCPRegistry

from ..api import _base_url, _request_json
from ..config import CONFIG_PATH, _load_config
from ..format import (
    COLOR_ASSISTANT,
    COLOR_DIM,
    COLOR_ERROR,
    COLOR_RESET,
    COLOR_WARN,
    _print_janus_logo,
)


def _ok(label: str, detail: str = "") -> None:
    suffix = f" {COLOR_DIM}{detail}{COLOR_RESET}" if detail else ""
    print(f"  {COLOR_ASSISTANT}●{COLOR_RESET} {label}{suffix}")


def _warn(label: str, detail: str = "") -> None:
    suffix = f" {COLOR_DIM}{detail}{COLOR_RESET}" if detail else ""
    print(f"  {COLOR_WARN}●{COLOR_RESET} {label}{suffix}")


def _fail(label: str, detail: str = "") -> None:
    suffix = f" {COLOR_DIM}{detail}{COLOR_RESET}" if detail else ""
    print(f"  {COLOR_ERROR}●{COLOR_RESET} {label}{suffix}")


def cmd_welcome(args: argparse.Namespace) -> int:
    """Shown when `janus` runs without a command: orient, don't overwhelm."""
    _print_janus_logo()
    print(f"{COLOR_DIM}JANUS — " + t("your personal assistant", "tu asistente personal") + COLOR_RESET + "\n")

    health = None
    try:
        health = _request_json("GET", f"{_base_url(args.host, args.port)}/health")
    except Exception:
        pass

    onboarded = (paths.janus_home() / "onboarding_state.json").exists() or paths.env_file().exists()
    profile = paths.active_profile_name()
    profile_label = profile or t("(none)", "(ninguno)")

    if health:
        _ok(t("runtime running", "runtime activo"),
            f"{health.get('provider', '?')}/{health.get('model', '?')} · mode={health.get('mode', '?')}")
    else:
        _warn(t("runtime not running", "runtime parado"), "janus serve")
    _ok(t("profile", "perfil"), f"{profile_label} · {paths.janus_home()}")

    print()
    if not onboarded:
        print(t(
            "It looks like Janus is not configured yet. Start here:",
            "Parece que Janus aún no está configurado. Empieza aquí:",
        ))
        print(f"  {COLOR_ASSISTANT}janus onboard{COLOR_RESET}    "
              + COLOR_DIM + t("guided setup (5 minutes)", "configuración guiada (5 minutos)") + COLOR_RESET)
    else:
        print(t("Common commands:", "Comandos habituales:"))
        print(f"  janus repl       {COLOR_DIM}" + t("chat in your terminal", "chatear en tu terminal") + COLOR_RESET)
        print(f"  janus serve      {COLOR_DIM}" + t("start the runtime (+ Telegram)", "arrancar el runtime (+ Telegram)") + COLOR_RESET)
        print(f"  janus status     {COLOR_DIM}" + t("full overview", "visión general") + COLOR_RESET)
        print(f"  janus mcp status {COLOR_DIM}" + t("integrations", "integraciones") + COLOR_RESET)
        print(f"  janus onboard    {COLOR_DIM}" + t("re-run guided setup", "repetir la configuración guiada") + COLOR_RESET)
    print(f"\n{COLOR_DIM}janus --help " + t("for everything else", "para todo lo demás") + COLOR_RESET)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    _print_janus_logo()
    print()

    exit_code = 0

    # --- Runtime ---
    print(t("Runtime", "Runtime"))
    health = None
    try:
        health = _request_json("GET", f"{_base_url(args.host, args.port)}/health")
    except Exception:
        pass
    from .serve import runtime_pid

    pid = runtime_pid()
    if health:
        mode = str(health.get("mode", "?"))
        detail = (
            f"{args.host}:{args.port} · v{health.get('version', '?')} · "
            f"{health.get('provider', '?')}/{health.get('model', '?')} · "
            f"memory={health.get('memory_backend', '?')}"
            + (f" · pid {pid}" if pid else "")
        )
        if mode == "stub":
            _warn(t("running in stub mode (no provider credentials)",
                    "activo en modo stub (sin credenciales de proveedor)"), detail)
        else:
            _ok(t("running", "activo"), detail + " · janus stop")
        scheduler = health.get("scheduler") or {}
        if scheduler:
            _ok(t("scheduler", "planificador"),
                ", ".join(f"{k}={v}" for k, v in scheduler.items()))
    elif pid is not None:
        _fail(
            t("process alive (pid {p}) but not answering /health on {hp}",
              "proceso vivo (pid {p}) pero no responde a /health en {hp}",
              p=pid, hp=f"{args.host}:{args.port}"),
            t("restart it with: janus restart (logs: {log})",
              "reinícialo con: janus restart (logs: {log})",
              log=str(paths.logs_dir() / 'runtime.log')),
        )
        exit_code = 2
    else:
        _fail(
            t("not reachable at {hp}", "no responde en {hp}", hp=f"{args.host}:{args.port}"),
            t("start it with: janus serve --background", "arráncalo con: janus serve --background"),
        )
        exit_code = 2

    # --- Telegram ---
    print()
    print("Telegram")
    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY")
    tg_enabled = os.getenv("AGENT_TELEGRAM_ENABLED", "true").lower() != "false"
    if not token:
        _warn(t("not configured", "sin configurar"),
              t("run: janus onboard (or set TELEGRAM_BOT_TOKEN in .env)",
                "ejecuta: janus onboard (o define TELEGRAM_BOT_TOKEN en .env)"))
    elif not tg_enabled:
        _warn(t("token present but bridge disabled", "token presente pero puente deshabilitado"),
              "AGENT_TELEGRAM_ENABLED=false")
    else:
        allowed = os.getenv("TELEGRAM_ALLOWED_USER_ID", "")
        detail = t("allowed user: {u}", "usuario permitido: {u}", u=allowed) if allowed else t(
            "no allowed user restriction!", "¡sin restricción de usuario!")
        _ok(t("configured", "configurado"), detail + " · janus telegram doctor")
        backend = os.getenv("AGENT_VOICE_BACKEND", "gemini").strip().lower()
        if backend == "off":
            _warn(t("voice transcription off", "transcripción de voz desactivada"))
        elif backend == "whisper":
            wmodel = os.getenv("AGENT_WHISPER_MODEL", "base")
            _ok(t("voice transcription: Whisper ({m}, local)", "transcripción de voz: Whisper ({m}, local)", m=wmodel))
        elif os.getenv("GEMINI_API_KEY"):
            _ok(t("voice transcription available (Gemini)", "transcripción de voz disponible (Gemini)"))
        else:
            _warn(t("voice transcription off (no GEMINI_API_KEY)",
                    "transcripción de voz desactivada (sin GEMINI_API_KEY)"))

    # --- MCP connectors ---
    print()
    print(t("MCP connectors", "Conectores MCP"))
    try:
        registry = MCPRegistry(store_path=paths.mcp_store_path())
        states = mcp_catalog.all_connector_states(registry)
        ready = [s["connector_id"] for s in states if s["state"] == "ready"]
        pending = [s for s in states if s["state"] not in {"ready", "available"}]
        available = [s["connector_id"] for s in states if s["state"] == "available"]
        if ready:
            _ok(t("{n} ready", "{n} listos", n=len(ready)), ", ".join(ready))
        for s in pending:
            _warn(f"{s['connector_id']}: {s['state']}",
                  ", ".join(s["missing_env"]) if s["missing_env"] else "")
        if available:
            _warn(t("{n} available to add", "{n} disponibles para añadir", n=len(available)),
                  ", ".join(available) + " · janus mcp status")
        if not states:
            _warn(t("none registered", "ninguno registrado"), "janus mcp status")
    except Exception as exc:
        _fail("MCP", str(exc))

    # --- Profile / paths / environment ---
    print()
    print(t("Profile & paths", "Perfil y rutas"))
    source = paths.home_source()
    profile_name = paths.active_profile_name()
    if source == "env":
        _ok(t("profile", "perfil"),
            t("(explicit JANUS_HOME from environment)", "(JANUS_HOME explícito del entorno)"))
    elif profile_name:
        _ok(t("profile", "perfil"), f"{profile_name} · janus profile list")
    else:
        _ok(t("profile", "perfil"),
            t("(none — using {src} resolution)", "(ninguno — resolución {src})", src=source))
    _ok("JANUS_HOME", f"{paths.janus_home()} ({source})")
    _ok(t("data", "datos"), str(paths.data_dir()))
    _ok(t("CLI config", "config CLI"), str(CONFIG_PATH))
    env_path = paths.env_file()
    if env_path.exists():
        _ok(".env", str(env_path))
    else:
        _warn(".env", t("missing — run: janus onboard", "no existe — ejecuta: janus onboard"))

    info = paths.detect_existing_config()
    if source == "checkout" and info["looks_configured"]:
        _warn(
            t("existing config detected in this checkout", "config existente detectada en este checkout"),
            t("{k} env keys, {c} MCP connectors enabled — use 'janus profile create <name> --use' for a clean home",
              "{k} claves en .env, {c} conectores MCP — usa 'janus profile create <nombre> --use' para un home limpio",
              k=info["env_keys_set"], c=info["connectors_enabled"]),
        )

    headless = paths.is_headless()
    _ok(t("environment", "entorno"),
        t("headless/VPS (no browser assumed)", "headless/VPS (sin navegador)") if headless
        else t("desktop (browser available)", "escritorio (con navegador)"))

    cfg = _load_config()
    print()
    print(COLOR_DIM + t(
        "user={u} · session={s} · lang={lang}",
        "usuario={u} · sesión={s} · idioma={lang}",
        u=cfg.get("user_id"), s=cfg.get("session_id"), lang=get_lang(),
    ) + COLOR_RESET)
    return exit_code
