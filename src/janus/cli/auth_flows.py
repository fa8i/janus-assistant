"""Provider auth flows runnable from the CLI (stdlib only, headless-friendly).

Currently: Microsoft OAuth2 device-code flow (Outlook / Microsoft Graph).
The flow prints a URL + short code the user can type on ANY device, so it
works on VPS/headless hosts, and returns a refresh token that Janus stores
in the profile's ``.env``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict

from janus.i18n import t


# ---------------------------------------------------------------------------
# Codex (ChatGPT OAuth) — uses the `codex` CLI's own login, no API key.
# ---------------------------------------------------------------------------

def codex_cli_available() -> bool:
    """True when the `codex` CLI is on PATH."""
    return shutil.which("codex") is not None


def codex_auth_home() -> Path:
    """Directory where the Codex CLI stores its OAuth tokens (~/.codex)."""
    override = os.getenv("CODEX_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codex"


def codex_logged_in() -> bool:
    """Best-effort check: True when Codex has stored OAuth credentials.

    Never reads the token itself — only checks that ``auth.json`` exists.
    """
    return (codex_auth_home() / "auth.json").exists()


def codex_login(*, timeout_seconds: int = 900) -> Dict[str, Any]:
    """Run `codex login`, inheriting the terminal so the user can authenticate.

    The Codex CLI drives the OAuth flow itself (it prints a URL/code that works
    on any device, so it is headless-friendly). Returns {ok, error?}. Janus
    never sees or stores the tokens — they live under ~/.codex/auth.json.
    """
    if not codex_cli_available():
        return {
            "ok": False,
            "error": t(
                "the 'codex' CLI is not installed (e.g. npm install -g @openai/codex)",
                "el CLI 'codex' no está instalado (p. ej. npm install -g @openai/codex)",
            ),
        }
    print(t(
        "Launching 'codex login' — follow the prompt to sign in with your ChatGPT account.",
        "Lanzando 'codex login' — sigue las indicaciones para entrar con tu cuenta de ChatGPT.",
    ))
    try:
        proc = subprocess.run(["codex", "login"], timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": t("login timed out", "el login caducó")}
    except Exception as exc:  # pragma: no cover - depends on local CLI
        return {"ok": False, "error": str(exc)}
    if proc.returncode != 0:
        return {"ok": False, "error": t(
            "codex login exited with code {c}", "codex login terminó con código {c}", c=proc.returncode,
        )}
    if not codex_logged_in():
        # Some CLI versions store auth elsewhere; treat a clean exit as success
        # but warn that we could not confirm the token file.
        return {"ok": True, "warning": t(
            "codex login finished but ~/.codex/auth.json was not found",
            "codex login terminó pero no se encontró ~/.codex/auth.json",
        )}
    return {"ok": True}

GRAPH_SCOPES = (
    "offline_access "
    "https://graph.microsoft.com/Mail.ReadWrite "
    "https://graph.microsoft.com/Mail.Send "
    "https://graph.microsoft.com/User.Read"
)


def _post_form(url: str, data: Dict[str, str], timeout: int = 30) -> Dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            return {"error": f"http_{exc.code}"}


def microsoft_device_flow(
    client_id: str,
    tenant: str = "common",
    *,
    scopes: str = GRAPH_SCOPES,
    timeout_seconds: int = 900,
) -> Dict[str, Any]:
    """Run the full device-code flow. Returns {ok, refresh_token?, error?}.

    Blocks (polling) until the user approves on another device or it times
    out. Prints the verification URL + code; never prints tokens.
    """
    base = f"https://login.microsoftonline.com/{urllib.parse.quote(tenant)}/oauth2/v2.0"
    device = _post_form(f"{base}/devicecode", {"client_id": client_id, "scope": scopes})
    if "device_code" not in device:
        return {
            "ok": False,
            "error": device.get("error_description") or device.get("error") or "device code request failed",
        }

    verification_uri = device.get("verification_uri", "https://microsoft.com/devicelogin")
    user_code = device.get("user_code", "?")
    print()
    print(t(
        "On any device, open: {u}\nand enter the code: {c}",
        "En cualquier dispositivo, abre: {u}\ne introduce el código: {c}",
        u=verification_uri, c=user_code,
    ))
    print(t("Waiting for you to approve (Ctrl+C to cancel)...",
            "Esperando a que lo apruebes (Ctrl+C para cancelar)..."))

    interval = int(device.get("interval", 5))
    deadline = time.monotonic() + min(timeout_seconds, int(device.get("expires_in", timeout_seconds)))
    while time.monotonic() < deadline:
        time.sleep(interval)
        token = _post_form(f"{base}/token", {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "client_id": client_id,
            "device_code": device["device_code"],
        })
        error = token.get("error")
        if not error:
            if token.get("refresh_token"):
                return {"ok": True, "refresh_token": token["refresh_token"]}
            return {"ok": False, "error": "no refresh_token in response (is offline_access in scopes?)"}
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        return {"ok": False, "error": token.get("error_description") or error}
    return {"ok": False, "error": "timed out waiting for device login"}
