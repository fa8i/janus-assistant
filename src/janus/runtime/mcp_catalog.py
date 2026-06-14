"""Declarative catalog of known/recommended MCP connectors.

The catalog drives onboarding, ``janus mcp status`` and quick registration:
each entry describes what the connector does, its category, how to install
it, which command it exposes, which environment variables it needs and how
authentication works. Credentials are never stored here — they live in
``.env`` (or the provider's own credential store) and are resolved at spawn
time by ``MCPRegistry`` through ``env_hints``.

Auth types:

- ``none``         no credentials needed.
- ``api_key``      a key/secret in an env var (.env).
- ``token``        a long-lived token in an env var (.env).
- ``oauth_local``  the MCP runs its own OAuth flow (needs a browser once;
                   headless hosts: run the flow on a desktop and copy the
                   credential file, or use SSH port forwarding).
- ``oauth_device`` device-code flow — works headless (URL + code to type on
                   any other device).

Connector lifecycle states (reported by :func:`connector_state`):

- ``ready``             registered, enabled, command found, credentials present
- ``disabled``          registered and usable but switched off
- ``needs_credentials`` registered but required env vars are missing
- ``needs_auth``        credentials env ok but the OAuth artifact is missing
- ``needs_install``     registered but its command cannot be resolved
- ``needs_config``      registered (sse) but its URL is a placeholder
- ``available``         known in the catalog, not registered yet
- ``unknown``           registered connector not present in the catalog
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from janus import paths
from janus.i18n import t

from .mcp_registry import MCPConnector, MCPRegistry

CATEGORIES = [
    "search",
    "web",
    "email",
    "calendar",
    "files",
    "productivity",
    "finance",
    "development",
    "browser",
    "custom",
]

CATEGORY_LABELS = {
    "search": ("Web search", "Búsqueda web"),
    "web": ("Web fetch", "Acceso web"),
    "email": ("Email", "Correo"),
    "calendar": ("Calendar", "Calendario"),
    "files": ("Files", "Archivos"),
    "productivity": ("Productivity & notes", "Productividad y notas"),
    "finance": ("Finance", "Finanzas"),
    "development": ("Development", "Desarrollo"),
    "browser": ("Browser automation", "Automatización de navegador"),
    "custom": ("Custom / templates", "Personalizados / plantillas"),
}

def _ensured_sandbox_dir() -> Path:
    sandbox = paths.sandbox_dir()
    sandbox.mkdir(parents=True, exist_ok=True)
    return sandbox


# NOTE: package/bin names verified against the npm registry (see
# tests/runtime/test_profiles_isolation.py for schema checks); entries marked
# command="npx" run through npx to avoid depending on bin names and need no
# separate install step (npx caches on first run).
CATALOG: Dict[str, Dict[str, Any]] = {
    # --- search / web ------------------------------------------------------
    "brave-search": {
        "name": "Brave Search",
        "category": "search",
        "recommended": True,
        "description_en": "Web search and news via the Brave Search API.",
        "description_es": "Búsqueda web y noticias con la API de Brave Search.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@brave/brave-search-mcp-server"},
        "command": "brave-search-mcp-server",
        "args": [],
        "env": [
            {"name": "BRAVE_API_KEY", "required": True, "secret": True,
             "hint": "free key at https://api.search.brave.com"},
        ],
        "auth": {"type": "api_key", "url": "https://api.search.brave.com"},
        "timeout_seconds": 60,
    },
    "fetch": {
        "name": "Web Fetch",
        "category": "web",
        "recommended": True,
        "description_en": "Fetch web pages as markdown (official MCP fetch server).",
        "description_es": "Descarga páginas web como markdown (servidor MCP oficial).",
        "kind": "stdio",
        "install": {"manager": "pip", "package": "mcp-server-fetch"},
        "command": "mcp-server-fetch",
        "args": [],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 60,
    },
    # --- email ---------------------------------------------------------------
    "gmail": {
        "name": "Gmail",
        "category": "email",
        "recommended": True,
        "description_en": "Read, search and send Gmail (community AutoAuth server).",
        "description_es": "Leer, buscar y enviar Gmail (servidor comunitario AutoAuth).",
        "kind": "stdio",
        "install": None,  # runs via npx
        "command": "npx",
        "args": ["-y", "@gongrzhe/server-gmail-autoauth-mcp"],
        "env": [],
        "auth": {
            "type": "oauth_local",
            "url": "https://console.cloud.google.com/apis/credentials",
            "check_path": "~/.gmail-mcp/credentials.json",
            "keys_path": "~/.gmail-mcp/gcp-oauth.keys.json",
            "callback_port": 3000,
            "setup_command": "npx -y @gongrzhe/server-gmail-autoauth-mcp auth",
            "notes_en": "Needs a Google Cloud OAuth client (Desktop) JSON at ~/.gmail-mcp/gcp-oauth.keys.json, then run the auth command once (opens a browser).",
            "notes_es": "Necesita un OAuth client (Desktop) de Google Cloud en ~/.gmail-mcp/gcp-oauth.keys.json y ejecutar una vez el comando de auth (abre navegador).",
            "setup_steps_en": [
                "Open https://console.cloud.google.com and create (or select) a project.",
                "APIs & Services → Library → search 'Gmail API' → Enable.",
                "APIs & Services → OAuth consent screen (new consoles: Google Auth Platform → Audience) → External.",
                "IMPORTANT — in 'Test users' click '+ Add users' and add the EXACT Gmail address you will authorize; while the app is in Testing mode any other account gets 'Error 403: access_denied'.",
                "APIs & Services → Credentials → Create credentials → OAuth client ID → Application type: 'Desktop app' → Create.",
                "Download the client JSON file — the wizard will copy it into place for you.",
            ],
            "setup_steps_es": [
                "Abre https://console.cloud.google.com y crea (o elige) un proyecto.",
                "APIs y servicios → Biblioteca → busca 'Gmail API' → Habilitar.",
                "APIs y servicios → Pantalla de consentimiento OAuth (consolas nuevas: Google Auth Platform → Audience/Público) → Externo.",
                "IMPORTANTE — en 'Usuarios de prueba' (Test users) pulsa '+ Add users' y añade EXACTAMENTE el Gmail que vas a autorizar; mientras la app esté en modo Testing cualquier otra cuenta recibe 'Error 403: access_denied'.",
                "APIs y servicios → Credenciales → Crear credenciales → ID de cliente OAuth → Tipo: 'Aplicación de escritorio' → Crear.",
                "Descarga el JSON del cliente — el asistente lo copiará a su sitio por ti.",
            ],
            "troubleshoot_en": (
                "Google shows 'Error 403: access_denied / app has not completed verification'? "
                "Your OAuth app is in Testing mode and the account you picked is not a Test user: "
                "OAuth consent screen → Audience → Test users → '+ Add users' → add that Gmail → retry the auth. "
                "Also make sure you pick that same account on the Google sign-in page."
            ),
            "troubleshoot_es": (
                "¿Google muestra 'Error 403: access_denied / la app no ha completado la verificación'? "
                "Tu app OAuth está en modo Testing y la cuenta elegida no es Test user: "
                "Pantalla de consentimiento OAuth → Audience/Público → Usuarios de prueba → '+ Add users' → añade ese Gmail → repite el auth. "
                "Asegúrate además de elegir esa misma cuenta en la pantalla de Google."
            ),
        },
        "timeout_seconds": 60,
    },
    "outlook-mail": {
        "name": "Outlook Mail",
        "category": "email",
        "recommended": False,
        "description_en": "Read and send Outlook/Microsoft 365 email (device-code auth, headless-friendly).",
        "description_es": "Leer y enviar correo Outlook/Microsoft 365 (auth por código de dispositivo, apta para VPS).",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "mcp-outlook-mail"},
        "command": "mcp-outlook",
        "args": [],
        "env": [
            {"name": "OUTLOOK_CLIENT_ID", "required": True, "secret": False,
             "hint": "Azure app registration client id"},
            {"name": "OUTLOOK_TENANT_ID", "required": False, "secret": False,
             "hint": "defaults to 'common' ('consumers' for personal accounts)"},
            {"name": "OUTLOOK_REFRESH_TOKEN", "required": True, "secret": True,
             "hint": "issued by the device-code login (the wizard obtains it for you)"},
        ],
        "auth": {
            "type": "oauth_device",
            "device_flow": "microsoft",
            "flow_provided": ["OUTLOOK_REFRESH_TOKEN"],
            "url": "https://portal.azure.com",
            "setup_steps_en": [
                "Open https://portal.azure.com → 'Microsoft Entra ID' → 'App registrations' → 'New registration'.",
                "Name it (e.g. 'Janus Mail'). Supported account types: 'Accounts in any organizational directory and personal Microsoft accounts'. Leave Redirect URI empty → Register.",
                "On the app's Overview page, copy the 'Application (client) ID' — that is your OUTLOOK_CLIENT_ID.",
                "Go to 'Authentication' → 'Advanced settings' → set 'Allow public client flows' to YES → Save.",
                "Go to 'API permissions' → 'Add a permission' → 'Microsoft Graph' → 'Delegated permissions' → add Mail.ReadWrite, Mail.Send and User.Read (no admin consent needed for personal use).",
                "Tenant: keep 'common' (or 'consumers' if it is a personal @outlook/@hotmail account).",
            ],
            "setup_steps_es": [
                "Abre https://portal.azure.com → 'Microsoft Entra ID' → 'Registros de aplicaciones' → 'Nuevo registro'.",
                "Ponle nombre (p.ej. 'Janus Mail'). Tipos de cuenta: 'Cuentas en cualquier directorio organizativo y cuentas Microsoft personales'. Deja la URI de redirección vacía → Registrar.",
                "En la página Información general, copia el 'Id. de aplicación (cliente)' — ese es tu OUTLOOK_CLIENT_ID.",
                "Ve a 'Autenticación' → 'Configuración avanzada' → 'Permitir flujos de cliente público' en SÍ → Guardar.",
                "Ve a 'Permisos de API' → 'Agregar un permiso' → 'Microsoft Graph' → 'Permisos delegados' → añade Mail.ReadWrite, Mail.Send y User.Read (sin consentimiento de admin para uso personal).",
                "Tenant: deja 'common' (o 'consumers' si es una cuenta personal @outlook/@hotmail).",
            ],
        },
        "timeout_seconds": 200,
    },
    # --- calendar -------------------------------------------------------------
    "google-calendar": {
        "name": "Google Calendar",
        "category": "calendar",
        "recommended": True,
        "description_en": "Read and create Google Calendar events.",
        "description_es": "Leer y crear eventos de Google Calendar.",
        "kind": "stdio",
        "install": None,
        "command": "npx",
        "args": ["-y", "@cocal/google-calendar-mcp"],
        "env": [
            {"name": "GOOGLE_OAUTH_CREDENTIALS", "required": True, "secret": False,
             "hint": "path to your Google OAuth client JSON (the wizard sets it for you)"},
        ],
        "auth": {
            "type": "oauth_local",
            "url": "https://console.cloud.google.com/apis/credentials",
            "keys_path": "~/.google-calendar-mcp/gcp-oauth.keys.json",
            "env_from_keys": {"GOOGLE_OAUTH_CREDENTIALS": "~/.google-calendar-mcp/gcp-oauth.keys.json"},
            "flow_provided": ["GOOGLE_OAUTH_CREDENTIALS"],
            "setup_command": "npx -y @cocal/google-calendar-mcp auth",
            "notes_en": "Uses a Google Cloud OAuth client (Desktop). You can REUSE the same JSON you created for Gmail — just enable the Google Calendar API in the same project.",
            "notes_es": "Usa un OAuth client (Desktop) de Google Cloud. Puedes REUTILIZAR el mismo JSON que creaste para Gmail — solo habilita la API de Google Calendar en el mismo proyecto.",
            "setup_steps_en": [
                "Open https://console.cloud.google.com (you can reuse the Gmail project).",
                "APIs & Services → Library → search 'Google Calendar API' → Enable.",
                "If you don't have one yet: OAuth consent screen → External → add your Google account under 'Test users' (skipping this causes 'Error 403: access_denied').",
                "Credentials → Create credentials → OAuth client ID → 'Desktop app' → download the JSON (or reuse Gmail's JSON).",
                "The wizard copies the JSON into place and runs the authorization (opens a browser).",
            ],
            "setup_steps_es": [
                "Abre https://console.cloud.google.com (puedes reutilizar el proyecto de Gmail).",
                "APIs y servicios → Biblioteca → busca 'Google Calendar API' → Habilitar.",
                "Si aún no lo hiciste: Pantalla de consentimiento OAuth → Externo → añade tu cuenta de Google en 'Usuarios de prueba' (saltarse esto provoca 'Error 403: access_denied').",
                "Credenciales → Crear credenciales → ID de cliente OAuth → 'Aplicación de escritorio' → descarga el JSON (o reutiliza el de Gmail).",
                "El asistente copia el JSON a su sitio y lanza la autorización (abre navegador).",
            ],
            "troubleshoot_en": (
                "Google shows 'Error 403: access_denied'? Add the Google account as a Test user "
                "(OAuth consent screen → Audience → Test users) and retry. Also confirm the "
                "Google Calendar API is enabled in the project."
            ),
            "troubleshoot_es": (
                "¿Google muestra 'Error 403: access_denied'? Añade la cuenta como Test user "
                "(Pantalla de consentimiento OAuth → Audience → Usuarios de prueba) y reintenta. "
                "Confirma también que la API de Google Calendar está habilitada en el proyecto."
            ),
        },
        "timeout_seconds": 60,
    },
    "icloud-caldav": {
        "name": "iCloud Calendar (CalDAV)",
        "category": "calendar",
        "recommended": False,
        "description_en": "Read/write calendar events on iCloud (or any CalDAV server). No browser needed.",
        "description_es": "Leer/crear eventos de calendario en iCloud (o cualquier CalDAV). Sin navegador.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "caldav-mcp"},
        "command": "caldav-mcp",
        "args": [],
        "env": [
            {"name": "CALDAV_BASE_URL", "required": True, "secret": False,
             "default": "https://caldav.icloud.com",
             "hint": "press Enter for iCloud; change only for another CalDAV server"},
            {"name": "CALDAV_USERNAME", "required": True, "secret": False,
             "hint": "your Apple ID / full email"},
            {"name": "CALDAV_PASSWORD", "required": True, "secret": True,
             "hint": "app-specific password (NOT your normal Apple ID password)"},
        ],
        "auth": {
            "type": "api_key",
            "url": "https://appleid.apple.com",
            "notes_en": "iCloud blocks your normal password for apps. You need a one-time "
                        "'app-specific password' generated at appleid.apple.com (requires "
                        "two-factor authentication on your Apple ID).",
            "notes_es": "iCloud bloquea tu contraseña normal para apps. Necesitas una "
                        "'contraseña específica de aplicación' que se genera en "
                        "appleid.apple.com (requiere verificación en dos pasos en tu Apple ID).",
            "setup_steps_en": [
                "Open https://appleid.apple.com and sign in with your Apple ID.",
                "Make sure Two-Factor Authentication is ON (Sign-In and Security → it must be enabled; app-specific passwords need it).",
                "Go to 'Sign-In and Security' → 'App-Specific Passwords' → '+' / 'Generate an app-specific password'.",
                "Name it (e.g. 'Janus') → continue → copy the password shown (format xxxx-xxxx-xxxx-xxxx).",
                "Paste it below as CALDAV_PASSWORD. For the URL just press Enter (iCloud default); use your Apple ID email as the username.",
            ],
            "setup_steps_es": [
                "Abre https://appleid.apple.com e inicia sesión con tu Apple ID.",
                "Asegúrate de tener activada la verificación en dos pasos (Inicio de sesión y seguridad → debe estar activa; las contraseñas de app la requieren).",
                "Ve a 'Inicio de sesión y seguridad' → 'Contraseñas específicas de app' → '+' / 'Generar una contraseña específica'.",
                "Ponle un nombre (p. ej. 'Janus') → continuar → copia la contraseña que aparece (formato xxxx-xxxx-xxxx-xxxx).",
                "Pégala abajo como CALDAV_PASSWORD. Para la URL solo pulsa Enter (iCloud por defecto); usa tu email de Apple ID como usuario.",
            ],
            "troubleshoot_en": "Authentication fails? Re-check you pasted the app-specific password "
                               "(xxxx-xxxx-xxxx-xxxx), NOT your normal Apple ID password, and that the "
                               "username is your full Apple ID email. If you can't generate one, enable "
                               "Two-Factor Authentication on your Apple ID first.",
            "troubleshoot_es": "¿Falla la autenticación? Verifica que pegaste la contraseña específica de app "
                               "(xxxx-xxxx-xxxx-xxxx), NO tu contraseña normal de Apple ID, y que el usuario es "
                               "tu email completo de Apple ID. Si no puedes generar una, activa antes la "
                               "verificación en dos pasos en tu Apple ID.",
        },
        "timeout_seconds": 60,
    },
    # --- files ----------------------------------------------------------------
    "filesystem-local": {
        "name": "Local Filesystem",
        "category": "files",
        "recommended": True,
        "description_en": "Sandboxed file access through the official MCP filesystem server.",
        "description_es": "Acceso a ficheros (sandbox) con el servidor MCP oficial de filesystem.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@modelcontextprotocol/server-filesystem"},
        "command": "mcp-server-filesystem",
        "args_factory": lambda: [str(_ensured_sandbox_dir())],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 60,
    },
    "gdrive": {
        "name": "Google Drive",
        "category": "files",
        "recommended": False,
        "description_en": "Search and read Google Drive files (reference server).",
        "description_es": "Buscar y leer archivos de Google Drive (servidor de referencia).",
        "kind": "stdio",
        "install": None,  # runs via npx
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-gdrive"],
        "env": [
            {"name": "GDRIVE_OAUTH_PATH", "required": True, "secret": False,
             "hint": "path to the Google OAuth client JSON (the wizard sets it for you)"},
            {"name": "GDRIVE_CREDENTIALS_PATH", "required": True, "secret": False,
             "hint": "where the authorized credentials are saved (the wizard sets it for you)"},
        ],
        "auth": {
            "type": "oauth_local",
            "url": "https://console.cloud.google.com/apis/credentials",
            "keys_path": "~/.gdrive-mcp/gcp-oauth.keys.json",
            "check_path": "~/.gdrive-mcp/credentials.json",
            "env_from_keys": {
                "GDRIVE_OAUTH_PATH": "~/.gdrive-mcp/gcp-oauth.keys.json",
                "GDRIVE_CREDENTIALS_PATH": "~/.gdrive-mcp/credentials.json",
            },
            "flow_provided": ["GDRIVE_OAUTH_PATH", "GDRIVE_CREDENTIALS_PATH"],
            "setup_command": (
                "GDRIVE_OAUTH_PATH=~/.gdrive-mcp/gcp-oauth.keys.json "
                "GDRIVE_CREDENTIALS_PATH=~/.gdrive-mcp/credentials.json "
                "npx -y @modelcontextprotocol/server-gdrive auth"
            ),
            "notes_en": "Uses a Google Cloud OAuth client (Desktop). You can REUSE the same JSON as Gmail/Calendar — just enable the Google Drive API in the same project.",
            "notes_es": "Usa un OAuth client (Desktop) de Google Cloud. Puedes REUTILIZAR el mismo JSON de Gmail/Calendar — solo habilita la API de Google Drive en el mismo proyecto.",
            "setup_steps_en": [
                "Open https://console.cloud.google.com (you can reuse the Gmail project).",
                "APIs & Services → Library → search 'Google Drive API' → Enable.",
                "If you don't have one yet: OAuth consent screen → External → add your Google account under 'Test users' (skipping this causes 'Error 403: access_denied').",
                "Credentials → Create credentials → OAuth client ID → 'Desktop app' → download the JSON (or reuse Gmail's JSON).",
                "The wizard copies the JSON into place and runs the authorization (opens a browser).",
            ],
            "setup_steps_es": [
                "Abre https://console.cloud.google.com (puedes reutilizar el proyecto de Gmail).",
                "APIs y servicios → Biblioteca → busca 'Google Drive API' → Habilitar.",
                "Si aún no lo hiciste: Pantalla de consentimiento OAuth → Externo → añade tu cuenta de Google en 'Usuarios de prueba' (saltarse esto provoca 'Error 403: access_denied').",
                "Credenciales → Crear credenciales → ID de cliente OAuth → 'Aplicación de escritorio' → descarga el JSON (o reutiliza el de Gmail).",
                "El asistente copia el JSON a su sitio y lanza la autorización (abre navegador).",
            ],
            "troubleshoot_en": (
                "Google shows 'Error 403: access_denied'? Add the Google account as a Test user "
                "(OAuth consent screen → Audience → Test users) and retry. Also confirm the "
                "Google Drive API is enabled in the project."
            ),
            "troubleshoot_es": (
                "¿Google muestra 'Error 403: access_denied'? Añade la cuenta como Test user "
                "(Pantalla de consentimiento OAuth → Audience → Usuarios de prueba) y reintenta. "
                "Confirma también que la API de Google Drive está habilitada en el proyecto."
            ),
        },
        "timeout_seconds": 90,
    },
    # --- productivity ----------------------------------------------------------
    "memory": {
        "name": "Memory (knowledge graph)",
        "category": "productivity",
        "recommended": False,
        "description_en": (
            "Entity/relation knowledge graph the agent fills ONLY when explicitly asked to. "
            "Starts empty and overlaps with Janus's built-in memory (conversation history + notes) — "
            "most users don't need it."
        ),
        "description_es": (
            "Grafo de entidades/relaciones que el agente rellena SOLO cuando se lo pides explícitamente. "
            "Empieza vacío y se solapa con la memoria nativa de Janus (historial + notas) — "
            "la mayoría de usuarios no lo necesita."
        ),
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@modelcontextprotocol/server-memory"},
        "command": "mcp-server-memory",
        "args": [],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 60,
    },
    "notion": {
        "name": "Notion",
        "category": "productivity",
        "recommended": False,
        "description_en": "Read and write Notion pages and databases.",
        "description_es": "Leer y escribir páginas y bases de datos de Notion.",
        "kind": "stdio",
        "install": None,
        "command": "npx",
        "args": ["-y", "@notionhq/notion-mcp-server"],
        "env": [
            {"name": "NOTION_TOKEN", "required": True, "secret": True,
             "hint": "internal integration token from notion.so/my-integrations"},
        ],
        "auth": {"type": "token", "url": "https://www.notion.so/my-integrations"},
        "timeout_seconds": 120,
    },
    "slack": {
        "name": "Slack",
        "category": "productivity",
        "recommended": False,
        "description_en": "Read channels and post messages in Slack.",
        "description_es": "Leer canales y publicar mensajes en Slack.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@modelcontextprotocol/server-slack"},
        "command": "mcp-server-slack",
        "args": [],
        "env": [
            {"name": "SLACK_BOT_TOKEN", "required": True, "secret": True,
             "hint": "xoxb-... bot token from api.slack.com/apps"},
            {"name": "SLACK_TEAM_ID", "required": True, "secret": False,
             "hint": "workspace/team id (starts with T)"},
        ],
        "auth": {"type": "token", "url": "https://api.slack.com/apps"},
        "timeout_seconds": 90,
    },
    "time": {
        "name": "Time & timezones",
        "category": "productivity",
        "recommended": False,
        "description_en": "Current time and timezone conversions (official server).",
        "description_es": "Hora actual y conversiones de zona horaria (servidor oficial).",
        "kind": "stdio",
        "install": {"manager": "pip", "package": "mcp-server-time"},
        "command": "mcp-server-time",
        "args": [],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 30,
    },
    # --- finance ----------------------------------------------------------------
    "yfinance-ts": {
        "name": "Yahoo Finance",
        "category": "finance",
        "recommended": True,
        "description_en": "Stock quotes, historical data, currencies and screeners.",
        "description_es": "Cotizaciones, históricos, divisas y screeners de bolsa.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "yfinance-mcp-ts"},
        "command": "yfinance-mcp-ts",
        "args": [],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 60,
    },
    # --- development -------------------------------------------------------------
    "github": {
        "name": "GitHub",
        "category": "development",
        "recommended": True,
        "description_en": "Repos, issues, PRs and code search on GitHub.",
        "description_es": "Repos, issues, PRs y búsqueda de código en GitHub.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@modelcontextprotocol/server-github"},
        "command": "mcp-server-github",
        "args": [],
        "env": [
            {"name": "GITHUB_PERSONAL_ACCESS_TOKEN", "required": True, "secret": True,
             "hint": "fine-grained PAT from github.com/settings/tokens"},
        ],
        "auth": {"type": "token", "url": "https://github.com/settings/tokens"},
        "timeout_seconds": 90,
    },
    # --- browser -------------------------------------------------------------------
    "puppeteer": {
        "name": "Browser (Puppeteer)",
        "category": "browser",
        "recommended": False,
        "description_en": "Drive a headless Chromium: navigate, click, screenshot. Heavy download on install.",
        "description_es": "Controla un Chromium headless: navegar, click, capturas. Descarga pesada al instalar.",
        "kind": "stdio",
        "install": {"manager": "npm", "package": "@modelcontextprotocol/server-puppeteer"},
        "command": "mcp-server-puppeteer",
        "args": [],
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 120,
    },
    # --- custom ---------------------------------------------------------------------
    "fetch-http": {
        "name": "Remote MCP endpoint (SSE)",
        "category": "custom",
        "recommended": False,
        "description_en": "Template to connect any remote HTTP/SSE MCP endpoint.",
        "description_es": "Plantilla para conectar cualquier endpoint MCP remoto HTTP/SSE.",
        "kind": "sse",
        "install": None,
        "url_placeholder": "https://example.invalid/sse",
        "env": [],
        "auth": {"type": "none"},
        "timeout_seconds": 60,
    },
}


def catalog_description(catalog_id: str) -> str:
    spec = CATALOG.get(catalog_id, {})
    return t(spec.get("description_en", ""), spec.get("description_es", ""))


def category_label(category: str) -> str:
    pair = CATEGORY_LABELS.get(category, (category, category))
    return t(*pair)


def auth_summary(catalog_id: str) -> str:
    """Human one-liner about how this connector authenticates."""
    spec = CATALOG.get(catalog_id)
    if not spec:
        return ""
    auth = spec.get("auth", {"type": "none"})
    kind = auth.get("type", "none")
    url = auth.get("url", "")
    if kind == "none":
        return t("no credentials needed", "no necesita credenciales")
    if kind == "api_key":
        return t("API key in .env ({u})", "API key en .env ({u})", u=url)
    if kind == "token":
        return t("access token in .env ({u})", "token de acceso en .env ({u})", u=url)
    if kind == "oauth_device":
        return t("device-code login (works on VPS/headless)",
                 "login por código de dispositivo (funciona en VPS/headless)")
    if kind == "oauth_local":
        return t("one-time browser OAuth (on a VPS: authorize on your computer and copy the credential file)",
                 "OAuth con navegador una vez (en VPS: autoriza en tu ordenador y copia el fichero de credenciales)")
    return kind


def build_default_config(catalog_id: str) -> Dict[str, Any]:
    """Connector config template with portable (relative/npx) commands."""
    spec = CATALOG[catalog_id]
    if spec["kind"] == "sse":
        return {"url": spec.get("url_placeholder", ""), "timeout_seconds": spec.get("timeout_seconds", 60)}
    args = spec.get("args", [])
    if "args_factory" in spec:
        args = spec["args_factory"]()
    config: Dict[str, Any] = {
        # Bare command name: MCPRegistry resolves it against the connector's
        # integrations dir (node_modules/.bin, .venv/bin) and PATH.
        "command": spec["command"],
        "args": list(args),
        "timeout_seconds": spec.get("timeout_seconds", 60),
    }
    hints = [item["name"] for item in spec.get("env", [])]
    if hints:
        config["env_hints"] = hints
    return config


def _env_value(name: str, env: Mapping[str, str], extra_env: Optional[Mapping[str, str]] = None) -> str:
    if extra_env and str(extra_env.get(name, "")).strip():
        return str(extra_env[name]).strip()
    return str(env.get(name, "")).strip()


def missing_env_vars(
    catalog_id: str,
    *,
    connector_config: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> List[str]:
    spec = CATALOG.get(catalog_id)
    if not spec:
        return []
    env = env if env is not None else os.environ
    inline = (connector_config or {}).get("env") if connector_config else None
    missing = []
    for item in spec.get("env", []):
        if not item.get("required"):
            continue
        if not _env_value(item["name"], env, inline):
            missing.append(item["name"])
    return missing


def auth_artifact_present(catalog_id: str) -> Optional[bool]:
    """True/False when the connector relies on an OAuth artifact file,
    None when not applicable."""
    spec = CATALOG.get(catalog_id)
    if not spec:
        return None
    check_path = (spec.get("auth") or {}).get("check_path")
    if not check_path:
        return None
    return Path(check_path).expanduser().exists()


def is_installed(catalog_id: str, registry: Optional[MCPRegistry] = None) -> bool:
    spec = CATALOG.get(catalog_id)
    if not spec:
        return False
    if spec.get("kind") == "sse":
        return True
    command = spec["command"]
    if command == "npx":
        return shutil.which("npx") is not None
    integration = paths.integrations_dir() / catalog_id
    for candidate in (
        integration / "node_modules" / ".bin" / command,
        integration / ".venv" / "bin" / command,
    ):
        if candidate.exists():
            return True
    if registry is not None:
        try:
            connector = registry.get(catalog_id)
            resolved = registry.resolve_stdio_command(connector)
            return bool(resolved) and (Path(resolved).exists() or shutil.which(resolved) is not None)
        except KeyError:
            pass
    return shutil.which(command) is not None


def connector_state(
    catalog_id: str,
    registry: Optional[MCPRegistry],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Compute the full lifecycle state of a connector (catalog or registered)."""
    spec = CATALOG.get(catalog_id)
    record: Optional[MCPConnector] = None
    if registry is not None:
        try:
            record = registry.get(catalog_id)
        except KeyError:
            record = None

    registered = record is not None
    enabled = bool(record and record.enabled)
    installed = is_installed(catalog_id, registry)
    config = dict(record.config) if record else {}
    missing = missing_env_vars(catalog_id, connector_config=config, env=env)
    authenticated = auth_artifact_present(catalog_id)

    if spec and spec.get("kind") != "sse" and registered and registry is not None and record is not None:
        resolved = registry.resolve_stdio_command(record)
        command_ok = bool(resolved) and (Path(resolved).exists() or shutil.which(resolved) is not None)
    elif registered and record is not None and record.kind == "sse":
        url = str(config.get("url", "")).strip()
        command_ok = bool(url) and "example.invalid" not in url
    else:
        command_ok = installed

    kind = (record.kind if record else (spec or {}).get("kind", "stdio"))
    if not registered:
        state = "available" if spec else "unknown"
    elif not command_ok:
        state = "needs_config" if kind == "sse" else "needs_install"
    elif missing:
        state = "needs_credentials"
    elif authenticated is False:
        state = "needs_auth"
    elif not enabled:
        state = "disabled"
    else:
        state = "ready"

    return {
        "connector_id": catalog_id,
        "name": spec["name"] if spec else catalog_id,
        "description": catalog_description(catalog_id) if spec else (record.description if record else ""),
        "kind": kind,
        "category": (spec or {}).get("category", "custom"),
        "recommended": bool((spec or {}).get("recommended")),
        "in_catalog": spec is not None,
        "installed": installed,
        "registered": registered,
        "enabled": enabled,
        "command_ok": command_ok,
        "missing_env": missing,
        "authenticated": authenticated,
        "auth_type": ((spec or {}).get("auth") or {}).get("type", "none") if spec else "none",
        "state": state,
    }


def all_connector_states(registry: Optional[MCPRegistry], *, env: Optional[Mapping[str, str]] = None) -> List[Dict[str, Any]]:
    ids = list(CATALOG.keys())
    if registry is not None:
        for item in registry.list_connectors():
            cid = str(item.get("connector_id", ""))
            if cid and cid not in ids:
                ids.append(cid)
    return [connector_state(cid, registry, env=env) for cid in ids]


def install_catalog_package(catalog_id: str, *, timeout_seconds: int = 600) -> Dict[str, Any]:
    """Install a catalog connector's package into the isolated integrations dir."""
    spec = CATALOG.get(catalog_id)
    if not spec:
        return {"ok": False, "error": f"'{catalog_id}' is not in the MCP catalog"}
    install = spec.get("install")
    if not install:
        if spec.get("command") == "npx" and shutil.which("npx") is None:
            return {
                "ok": False,
                "error": t(
                    "npx not found. Install Node.js (https://nodejs.org) and retry.",
                    "npx no encontrado. Instala Node.js (https://nodejs.org) y reintenta.",
                ),
            }
        return {"ok": True, "skipped": True, "reason": "no installation required (runs via npx or remote)"}
    manager = install["manager"]
    package = install["package"]
    target_dir = paths.integrations_dir() / catalog_id
    target_dir.mkdir(parents=True, exist_ok=True)
    if manager == "npm":
        npm = shutil.which("npm")
        if not npm:
            return {
                "ok": False,
                "error": t(
                    "npm not found. Install Node.js (https://nodejs.org) and retry.",
                    "npm no encontrado. Instala Node.js (https://nodejs.org) y reintenta.",
                ),
            }
        cmd = [npm, "install", "--prefix", str(target_dir), package]
    elif manager == "pip":
        import sys

        venv_dir = target_dir / ".venv"
        if not (venv_dir / "bin" / "pip").exists():
            subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=False, timeout=timeout_seconds)
        cmd = [str(venv_dir / "bin" / "pip"), "install", package]
    else:
        return {"ok": False, "error": f"unsupported manager '{manager}'"}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"installation timed out after {timeout_seconds}s"}
    return {
        "ok": proc.returncode == 0,
        "package": package,
        "manager": manager,
        "target_dir": str(target_dir),
        "return_code": proc.returncode,
        "stderr_tail": proc.stderr[-2000:] if proc.returncode != 0 else "",
    }
