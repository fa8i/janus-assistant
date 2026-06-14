import argparse
import json
import os
import shutil
from typing import List, Optional

from janus import paths
from janus.i18n import t
from janus.runtime.model_defaults import DEFAULT_AGENT_PROVIDER, get_model_preset, provider_key_env

from ..api import _base_url, _request_json
from ..config import CONFIG_PATH, _default_config, _load_config, _read_env_file_var, _save_config
from ..format import COLOR_DIM, COLOR_RESET


def _switch_model(args: argparse.Namespace, *, provider: str, model: str, label: str) -> int:
    base = _base_url(args.host, args.port)
    response = _request_json(
        "POST",
        f"{base}/model",
        {
            "user_id": args.user_id,
            "provider": provider,
            "model": model,
        },
    )
    previous = response.get("previous", {}) if isinstance(response, dict) else {}
    previous_model = str(previous.get("model", "unknown"))
    print(
        f"Model switched to {label}: {provider}/{model}\n"
        f"Previous: {previous_model}\n"
        "Applies on next request."
    )
    return 0


def cmd_model_pro(args: argparse.Namespace) -> int:
    preset = get_model_preset("pro")
    return _switch_model(args, provider=preset["provider"], model=preset["model"], label=preset["label"])


def cmd_model_flash(args: argparse.Namespace) -> int:
    preset = get_model_preset("flash")
    return _switch_model(args, provider=preset["provider"], model=preset["model"], label=preset["label"])

def cmd_doctor(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    checks: List[tuple[str, str, str, str]] = []

    def add_check(name: str, level: str, detail: str, fix: str = "") -> None:
        checks.append((name, level, detail, fix))

    runtime_mode = "unknown"
    runtime_provider: Optional[str] = None

    try:
        health = _request_json("GET", f"{base}/health")
        runtime_mode = str(health.get("mode", "unknown"))
        raw_provider = health.get("provider")
        if isinstance(raw_provider, str) and raw_provider.strip():
            runtime_provider = raw_provider.strip().lower()
        add_check("runtime_reachable", "ok", f"mode={runtime_mode} ({base})")
    except Exception as exc:
        add_check(
            "runtime_reachable", "fail", str(exc),
            t("start it with: janus serve", "arráncalo con: janus serve"),
        )

    env_path = paths.env_file()
    if env_path.exists():
        add_check("env_file", "ok", str(env_path))
    else:
        add_check(
            "env_file", "warn",
            t("{p} does not exist", "{p} no existe", p=str(env_path)),
            t("run: janus onboard", "ejecuta: janus onboard"),
        )

    add_check(
        "notify_send_installed",
        "ok" if shutil.which("notify-send") is not None else "warn",
        "checked in PATH",
        "" if shutil.which("notify-send") else t(
            "desktop notifications disabled (optional; install libnotify)",
            "notificaciones de escritorio desactivadas (opcional; instala libnotify)",
        ),
    )

    provider = (runtime_provider or os.getenv("AGENT_PROVIDER", DEFAULT_AGENT_PROVIDER)).lower()
    if provider == "local":
        base_url = os.getenv("LOCAL_API_BASE") or _read_env_file_var("LOCAL_API_BASE", env_path)
        add_check(
            "provider_local_endpoint",
            "ok" if base_url else "warn",
            base_url or "LOCAL_API_BASE not set (default http://localhost:1234/v1)",
            "" if base_url else t("set LOCAL_API_BASE or run: janus onboard",
                                  "define LOCAL_API_BASE o ejecuta: janus onboard"),
        )
    elif provider == "codex":
        from ..auth_flows import codex_logged_in

        codex_available = shutil.which("codex") is not None
        add_check(
            "codex_cli_installed",
            "ok" if codex_available else "fail",
            "checked in PATH",
            "" if codex_available else t(
                "install it, e.g. npm install -g @openai/codex",
                "instálalo, p. ej. npm install -g @openai/codex",
            ),
        )
        if codex_logged_in():
            add_check("provider_auth", "ok", "codex OAuth session present (~/.codex/auth.json)")
        else:
            add_check(
                "provider_auth", "warn",
                t("no codex OAuth session found", "no se encontró sesión OAuth de codex"),
                t("run: codex login  (or: janus onboard)", "ejecuta: codex login  (o: janus onboard)"),
            )
    else:
        key_name = provider_key_env(provider)
        key_present = bool(os.getenv(key_name))
        key_in_dotenv = bool(_read_env_file_var(key_name, env_path))
        fix_key = t(
            "add {k} to {p} or run: janus onboard",
            "añade {k} a {p} o ejecuta: janus onboard",
            k=key_name, p=str(env_path),
        )
        if key_present:
            add_check("provider_key_present", "ok", key_name)
        elif key_in_dotenv:
            add_check("provider_key_present", "ok", f"{key_name} (.env)")
        elif runtime_mode == "stub":
            add_check(
                "provider_key_present", "warn",
                t("{k} missing (runtime in demo/stub mode)", "{k} ausente (runtime en modo demo/stub)", k=key_name),
                fix_key,
            )
        elif runtime_mode == "agentify":
            add_check("provider_key_present", "warn",
                      f"{key_name} not visible to CLI shell (runtime={provider})", fix_key)
        else:
            add_check("provider_key_present", "fail", f"{key_name} missing", fix_key)

    token = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_API_KEY")
    if token:
        add_check("telegram", "ok",
                  t("token present — janus telegram doctor for full checks",
                    "token presente — janus telegram doctor para el chequeo completo"))
    else:
        add_check("telegram", "warn",
                  t("not configured (optional)", "sin configurar (opcional)"),
                  t("run: janus onboard", "ejecuta: janus onboard"))

    has_fail = False
    for name, level, detail, fix in checks:
        has_fail = has_fail or (level == "fail")
        mark = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}.get(level, "INFO")
        print(f"[{mark}] {name}: {detail}")
        if fix and level in {"warn", "fail"}:
            print(f"       {COLOR_DIM}→ {fix}{COLOR_RESET}")

    return 0 if not has_fail else 2


def cmd_setup(_args: argparse.Namespace) -> int:
    cfg = _load_config()
    print("Assistant setup wizard (press Enter to keep current value)")

    host = input(f"Host [{cfg.get('host', '127.0.0.1')}]: ").strip() or str(cfg.get("host", "127.0.0.1"))
    port_in = input(f"Port [{cfg.get('port', 8787)}]: ").strip()
    port = int(port_in) if port_in else int(cfg.get("port", 8787))
    user_id = input(f"User ID [{cfg.get('user_id', 'cli_user')}]: ").strip() or str(cfg.get("user_id", "cli_user"))
    session_id = input(f"Session ID [{cfg.get('session_id', 'cli_session')}]: ").strip() or str(cfg.get("session_id", "cli_session"))
    auto = input(
        f"Auto-approve permissions (true/false) [{str(cfg.get('auto_approve', False)).lower()}]: "
    ).strip().lower()
    if auto:
        auto_approve = auto in {"true", "1", "yes", "y", "on"}
    else:
        auto_approve = bool(cfg.get("auto_approve", False))

    stream_in = input(
        f"Enable stream by default (true/false) [{str(cfg.get('stream', True)).lower()}]: "
    ).strip().lower()
    if stream_in:
        stream = stream_in in {"true", "1", "yes", "y", "on"}
    else:
        stream = bool(cfg.get("stream", True))

    scopes_in = input(
        "Default scopes (comma separated) "
        f"[{','.join(cfg.get('default_scopes', []))}]: "
    ).strip()
    if scopes_in:
        default_scopes = [s.strip() for s in scopes_in.split(",") if s.strip()]
    else:
        default_scopes = list(cfg.get("default_scopes", []))

    updated = {
        "host": host,
        "port": port,
        "user_id": user_id,
        "session_id": session_id,
        "stream": stream,
        "auto_approve": auto_approve,
        "default_scopes": default_scopes,
    }
    _save_config(updated)
    print(f"Saved config to {CONFIG_PATH}")
    return 0


def cmd_permissions_list(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    import urllib.parse
    query = urllib.parse.urlencode({"user_id": args.user_id})
    response = _request_json("GET", f"{base}/permissions?{query}")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0


def cmd_permissions_policy(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    response = _request_json("GET", f"{base}/permissions/policy")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0


def cmd_permissions_set(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    response = _request_json(
        "POST",
        f"{base}/permissions/decision",
        {"user_id": args.user_id, "tool_name": args.tool_name, "decision": args.decision},
    )
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0


def cmd_config_show(_args: argparse.Namespace) -> int:
    config = _load_config()
    print(json.dumps(config, ensure_ascii=True, indent=2))
    return 0


def cmd_config_set(args: argparse.Namespace) -> int:
    config = _load_config()
    if args.host is not None:
        config["host"] = args.host
    if args.port is not None:
        config["port"] = int(args.port)
    if args.user_id is not None:
        config["user_id"] = args.user_id
    if args.session_id is not None:
        config["session_id"] = args.session_id
    if getattr(args, "stream", None) is True:
        config["stream"] = True
    if getattr(args, "no_stream", None) is True:
        config["stream"] = False
    if getattr(args, "auto_approve", None) is True:
        config["auto_approve"] = True
    if getattr(args, "no_auto_approve", None) is True:
        config["auto_approve"] = False
    if args.default_scope:
        config["default_scopes"] = list(args.default_scope)
    if getattr(args, "lang", None) is not None:
        config["lang"] = "" if args.lang == "auto" else args.lang
    _save_config(config)
    print(f"Saved config to {CONFIG_PATH}")
    return 0


def cmd_config_reset(_args: argparse.Namespace) -> int:
    _save_config(_default_config())
    print(f"Reset config at {CONFIG_PATH}")
    return 0


def cmd_audit_list(args: argparse.Namespace) -> int:
    base = _base_url(args.host, args.port)
    import urllib.parse
    params = {"limit": args.limit}
    if args.user_id:
        params["user_id"] = args.user_id
    query = urllib.parse.urlencode(params)
    response = _request_json("GET", f"{base}/audit/events?{query}")
    print(json.dumps(response, ensure_ascii=True, indent=2))
    return 0
