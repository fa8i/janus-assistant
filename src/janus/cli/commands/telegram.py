"""`janus telegram doctor` — end-to-end checks for the Telegram bridge."""

import argparse
import json
import os
import subprocess
import urllib.request

from janus.i18n import t

from ..api import _base_url, _request_json
from ..format import COLOR_DIM, COLOR_RESET


def _check(level: str, name: str, detail: str, fix: str = "") -> None:
    mark = {"ok": "OK", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}[level]
    print(f"[{mark}] {name}: {detail}")
    if fix:
        print(f"       {COLOR_DIM}→ {fix}{COLOR_RESET}")


def _get_me(token: str) -> dict:
    url = f"https://api.telegram.org/bot{token}/getMe"
    with urllib.request.urlopen(url, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cmd_telegram_doctor(args: argparse.Namespace) -> int:
    failures = 0

    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY")
    if not token:
        _check(
            "fail", "token",
            t("TELEGRAM_BOT_TOKEN is not set", "TELEGRAM_BOT_TOKEN no está definido"),
            t("create a bot with @BotFather and run: janus onboard",
              "crea un bot con @BotFather y ejecuta: janus onboard"),
        )
        return 2

    username = None
    try:
        payload = _get_me(token)
        if payload.get("ok"):
            username = str(payload.get("result", {}).get("username", ""))
            _check("ok", "token", t("valid (bot @{u})", "válido (bot @{u})", u=username))
        else:
            failures += 1
            _check("fail", "token",
                   t("rejected by Telegram API", "rechazado por la API de Telegram"),
                   t("regenerate it with @BotFather and update .env",
                     "regenéralo con @BotFather y actualiza .env"))
    except Exception as exc:
        failures += 1
        _check("fail", "telegram_api", str(exc),
               t("check your internet connection", "revisa tu conexión a internet"))

    if os.getenv("AGENT_TELEGRAM_ENABLED", "true").lower() == "false":
        _check("warn", "bridge",
               "AGENT_TELEGRAM_ENABLED=false",
               t("set it to true in .env to start the bot with the runtime",
                 "ponlo a true en .env para arrancar el bot junto al runtime"))

    allowed = os.getenv("TELEGRAM_ALLOWED_USER_ID", "")
    if allowed:
        _check("ok", "allowed_user", allowed)
    else:
        _check("warn", "allowed_user",
               t("not set — anyone could talk to your bot",
                 "sin definir — cualquiera podría hablar con tu bot"),
               t("send a message to @userinfobot to get your id, then set TELEGRAM_ALLOWED_USER_ID in .env",
                 "envía un mensaje a @userinfobot para obtener tu id y define TELEGRAM_ALLOWED_USER_ID en .env"))

    try:
        health = _request_json("GET", f"{_base_url(args.host, args.port)}/health")
        _check("ok", "runtime", f"{args.host}:{args.port} mode={health.get('mode', '?')}")
    except Exception:
        failures += 1
        _check("fail", "runtime",
               t("not reachable at {hp}", "no responde en {hp}", hp=f"{args.host}:{args.port}"),
               t("start it with: janus serve", "arráncalo con: janus serve"))

    voice_backend = os.getenv("AGENT_VOICE_BACKEND", "gemini").strip().lower()
    if voice_backend == "off":
        _check("warn", "voice", t("voice transcription disabled", "transcripción de voz desactivada"))
    elif voice_backend == "whisper":
        try:
            import whisper  # noqa: F401
            _check("ok", "voice", t("Whisper (local) ready", "Whisper (local) listo"))
        except Exception:
            _check("warn", "voice",
                   t("Whisper selected but not installed — pip install 'janus-assistant[voice]'",
                     "Whisper seleccionado pero sin instalar — pip install 'janus-assistant[voice]'"))
    elif os.getenv("GEMINI_API_KEY"):
        _check("ok", "voice", t("GEMINI_API_KEY present (voice notes enabled)",
                                "GEMINI_API_KEY presente (notas de voz activas)"))
    else:
        _check("warn", "voice",
               t("no GEMINI_API_KEY — voice notes will be rejected politely",
                 "sin GEMINI_API_KEY — las notas de voz se rechazarán con aviso"))

    try:
        probe = subprocess.run(
            ["pgrep", "-f", "janus.telegram|telegram-bot/bot.py"],
            capture_output=True, text=True, timeout=5,
        )
        if probe.returncode == 0:
            _check("ok", "bot_process",
                   t("running (pid {p})", "en ejecución (pid {p})", p=probe.stdout.split()[0]))
        else:
            _check("warn", "bot_process",
                   t("not running", "no está en ejecución"),
                   t("start it with: janus bot (or janus serve, which launches both)",
                     "arráncalo con: janus bot (o janus serve, que lanza ambos)"))
    except Exception:
        pass

    if username and not failures:
        print()
        print(t(
            "All set. Open https://t.me/{u} and send /start to begin.",
            "Todo listo. Abre https://t.me/{u} y envía /start para empezar.",
            u=username,
        ))
    return 0 if failures == 0 else 2
