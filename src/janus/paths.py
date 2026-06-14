"""Central path resolution for Janus.

``JANUS_HOME`` (where .env, data, prompts and skills live) is resolved with
this precedence:

1. ``JANUS_HOME`` env var — explicit override, always wins.
2. ``JANUS_PROFILE`` env var — named profile from the profile registry.
3. The active profile recorded in ``~/.config/janus/profiles.json``.
4. A detected repository checkout (the VPS/dev layout) walking up from the
   cwd and from the installed package (editable installs).
5. XDG default ``~/.local/share/janus``, seeded from packaged defaults.

Profiles let a personal/production configuration coexist with clean test or
end-user homes: each profile is just a separate JANUS_HOME directory.

Precedence for every derived path: specific env var > JANUS_HOME-derived >
default. Existing ``AGENT_*`` env overrides keep working.
"""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

PACKAGE_ROOT = Path(__file__).resolve().parent


def harden_secret_file(path: Path) -> None:
    """Restrict a secrets file (e.g. .env) to the owner."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def update_env_file(env_path: Path, updates: Dict[str, str]) -> None:
    """Set keys in a .env file, replacing existing lines and appending new ones."""
    if not updates:
        return
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    pending = dict(updates)
    out = []
    for raw in lines:
        stripped = raw.strip()
        replaced = False
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                out.append(f"{key}={pending.pop(key)}")
                replaced = True
        if not replaced:
            out.append(raw)
    for key, value in pending.items():
        out.append(f"{key}={value}")
    env_path.write_text("\n".join(out).rstrip("\n") + "\n", encoding="utf-8")
    harden_secret_file(env_path)


def _xdg(env_name: str, fallback: str) -> Path:
    raw = os.getenv(env_name)
    base = Path(raw).expanduser() if raw else Path.home() / fallback
    return base


def xdg_config_home() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def xdg_data_home() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share")


def xdg_cache_home() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache")


def _is_checkout(candidate: Path) -> bool:
    return (candidate / "services" / "agent-runtime").is_dir() and (
        candidate / "pyproject.toml"
    ).is_file()


def find_checkout_root(start: Optional[Path] = None) -> Optional[Path]:
    """Locate a Janus repository checkout.

    Walks upwards from ``start`` (default: cwd), then from the installed
    package location (covers editable installs where ``src/janus`` lives
    inside the checkout). Returns None for plain pip installs.
    """
    bases = []
    if start is not None:
        bases.append(Path(start))
    bases.append(Path.cwd())
    bases.append(PACKAGE_ROOT)
    for base in bases:
        try:
            current = base.resolve()
        except OSError:
            continue
        for candidate in (current, *current.parents):
            if _is_checkout(candidate):
                return candidate
    return None


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

def profiles_file() -> Path:
    return xdg_config_home() / "janus" / "profiles.json"


def load_profiles() -> Dict[str, Any]:
    path = profiles_file()
    if not path.exists():
        return {"active": None, "profiles": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "active": raw.get("active"),
                "profiles": dict(raw.get("profiles", {})),
            }
    except Exception:
        pass
    return {"active": None, "profiles": {}}


def _save_profiles(data: Dict[str, Any]) -> None:
    path = profiles_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=True, indent=2), encoding="utf-8")


def profile_home(name: str) -> Optional[Path]:
    raw = load_profiles()["profiles"].get(name)
    return Path(raw).expanduser().resolve() if raw else None


def create_profile(name: str, home: Optional[Path] = None, *, activate: bool = False) -> Path:
    """Register (and seed) a profile. Never touches other profiles' data."""
    name = name.strip()
    if not name or any(c in name for c in "/\\ "):
        raise ValueError("profile names must be non-empty, without spaces or slashes")
    data = load_profiles()
    if home is None:
        existing = data["profiles"].get(name)
        home = Path(existing).expanduser() if existing else xdg_data_home() / "janus" / "profiles" / name
    home = home.expanduser().resolve()
    home.mkdir(parents=True, exist_ok=True)
    seed_defaults(home)
    data["profiles"][name] = str(home)
    if activate:
        data["active"] = name
    _save_profiles(data)
    reset_cached_paths()
    return home


def set_active_profile(name: Optional[str]) -> None:
    data = load_profiles()
    if name is not None and name not in data["profiles"]:
        raise KeyError(name)
    data["active"] = name
    _save_profiles(data)
    reset_cached_paths()


def remove_profile(name: str) -> Optional[Path]:
    """Unregister a profile. Its directory is left intact on disk."""
    data = load_profiles()
    raw = data["profiles"].pop(name, None)
    if data.get("active") == name:
        data["active"] = None
    _save_profiles(data)
    reset_cached_paths()
    return Path(raw).expanduser().resolve() if raw else None


def active_profile_name() -> Optional[str]:
    """Name of the profile that resolution would use (env or registry)."""
    if os.getenv("JANUS_HOME") or os.getenv("AGENT_REPO_ROOT"):
        return None
    env_profile = os.getenv("JANUS_PROFILE")
    data = load_profiles()
    if env_profile and env_profile in data["profiles"]:
        return env_profile
    active = data.get("active")
    if active and active in data["profiles"]:
        return str(active)
    return None


def home_source() -> str:
    """How the current JANUS_HOME was chosen (for status/diagnostics)."""
    if os.getenv("JANUS_HOME") or os.getenv("AGENT_REPO_ROOT"):
        return "env"
    name = active_profile_name()
    if name:
        return f"profile:{name}"
    if find_checkout_root() is not None:
        return "checkout"
    return "xdg"


@lru_cache(maxsize=1)
def janus_home() -> Path:
    env = os.getenv("JANUS_HOME") or os.getenv("AGENT_REPO_ROOT")
    if env:
        home = Path(env).expanduser().resolve()
        home.mkdir(parents=True, exist_ok=True)
        return home
    name = active_profile_name()
    if name:
        home = profile_home(name)
        if home is not None:
            home.mkdir(parents=True, exist_ok=True)
            return home
    checkout = find_checkout_root()
    if checkout is not None:
        return checkout
    home = (xdg_data_home() / "janus").resolve()
    home.mkdir(parents=True, exist_ok=True)
    seed_defaults(home)
    return home


def reset_cached_paths() -> None:
    """Clear cached resolution (tests or after changing JANUS_HOME/profile)."""
    janus_home.cache_clear()


def is_checkout_mode() -> bool:
    return _is_checkout(janus_home())


def is_headless() -> bool:
    """Best-effort detection of a headless/VPS environment (no browser/GUI).

    Override with JANUS_HEADLESS=true/false.
    """
    override = os.getenv("JANUS_HEADLESS", "").strip().lower()
    if override in {"1", "true", "yes", "on"}:
        return True
    if override in {"0", "false", "no", "off"}:
        return False
    if os.getenv("SSH_CONNECTION") or os.getenv("SSH_TTY"):
        return True
    if sys.platform == "darwin":
        return False
    return not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def detect_existing_config(home: Optional[Path] = None) -> Dict[str, Any]:
    """Inspect a JANUS_HOME for signs of an existing (possibly personal)
    configuration WITHOUT exposing any secret values or connector details.
    """
    target = home if home is not None else janus_home()
    info: Dict[str, Any] = {
        "home": str(target),
        "env_file": False,
        "env_keys_set": 0,
        "connectors_enabled": 0,
        "has_databases": False,
        "looks_configured": False,
    }
    env_path = target / ".env"
    if env_path.exists():
        info["env_file"] = True
        try:
            for raw in env_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                value = line.split("=", 1)[1].strip().strip('"').strip("'")
                if value:
                    info["env_keys_set"] += 1
        except Exception:
            pass
    if _is_checkout(target):
        data = target / "services" / "agent-runtime" / "data"
    else:
        data = target / "data"
    store = data / "mcp_connectors.json"
    if store.exists():
        try:
            connectors = json.loads(store.read_text(encoding="utf-8"))
            if isinstance(connectors, list):
                info["connectors_enabled"] = sum(1 for c in connectors if isinstance(c, dict) and c.get("enabled"))
        except Exception:
            pass
    info["has_databases"] = any((data / name).exists() for name in ("runtime.db", "memory.db"))
    info["looks_configured"] = bool(
        info["env_keys_set"] or info["connectors_enabled"] or info["has_databases"]
    )
    return info


# ---------------------------------------------------------------------------
# Derived directories
# ---------------------------------------------------------------------------

def data_dir() -> Path:
    if env := os.getenv("JANUS_DATA_DIR"):
        path = Path(env).expanduser().resolve()
    elif is_checkout_mode():
        path = janus_home() / "services" / "agent-runtime" / "data"
    else:
        path = janus_home() / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runtime_config_dir() -> Path:
    if is_checkout_mode():
        return janus_home() / "services" / "agent-runtime" / "config"
    return janus_home() / "config"


def sandbox_dir() -> Path:
    if env := os.getenv("AGENT_SANDBOX_DIR"):
        return Path(env).expanduser().resolve()
    if is_checkout_mode():
        return janus_home() / "services" / "agent-runtime" / "sandbox"
    return janus_home() / "sandbox"


def workspace_dir() -> Path:
    if env := os.getenv("AGENT_WORKSPACE_DIR"):
        return Path(env).expanduser().resolve()
    return janus_home()


def prompts_dir() -> Path:
    if env := os.getenv("JANUS_PROMPTS_DIR"):
        return Path(env).expanduser().resolve()
    if is_checkout_mode():
        return janus_home() / "docs" / "personal_assistant_mvp"
    return janus_home() / "prompts"


def skills_dir() -> Path:
    if env := os.getenv("AGENT_SKILLS_DIR"):
        return Path(env).expanduser().resolve()
    if is_checkout_mode():
        return janus_home() / "SKILLS"
    return janus_home() / "skills"


def integrations_dir() -> Path:
    return data_dir() / "integrations" / "mcp"


def logs_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cli_config_dir() -> Path:
    if env := os.getenv("JANUS_CONFIG_DIR"):
        return Path(env).expanduser().resolve()
    return xdg_config_home() / "janus"


def cache_dir() -> Path:
    return xdg_cache_home() / "janus"


# ---------------------------------------------------------------------------
# Concrete files (env overrides preserved from the previous layout)
# ---------------------------------------------------------------------------

def env_file() -> Path:
    return janus_home() / ".env"


def env_example_file() -> Path:
    if is_checkout_mode():
        return janus_home() / ".env.example"
    return PACKAGE_ROOT / "_defaults" / "env.example"


def agent_settings_path() -> Path:
    return Path(
        os.getenv("AGENT_SETTINGS_PATH", str(data_dir() / "agent_settings.json"))
    ).expanduser().resolve()


def permission_policy_path() -> Path:
    return Path(
        os.getenv(
            "AGENT_PERMISSION_POLICY_PATH",
            str(runtime_config_dir() / "permission_policy.json"),
        )
    ).expanduser().resolve()


def runtime_db_path() -> Path:
    return data_dir() / "runtime.db"


def memory_db_path() -> Path:
    return Path(
        os.getenv("AGENT_MEMORY_SQLITE_PATH", str(data_dir() / "memory.db"))
    ).expanduser().resolve()


def mcp_store_path() -> Path:
    return data_dir() / "mcp_connectors.json"


_PROMPT_FILES = {
    "system": "SYSTEM_PROMPT.md",
    "identity": "IDENTITY.md",
    "soul": "SOUL.md",
    "user": "USER.md",
    "tools": "TOOLS.md",
    "memory": "MEMORY.md",
    "heartbeat": "HEARTBEAT.md",
}

_PROMPT_ENV_VARS = {
    "system": "AGENT_SYSTEM_PROMPT_PATH",
    "identity": "AGENT_IDENTITY_PATH",
    "soul": "AGENT_SOUL_PATH",
    "user": "AGENT_USER_PROMPT_PATH",
    "tools": "AGENT_TOOLS_PROMPT_PATH",
    "memory": "AGENT_MEMORY_PROMPT_PATH",
    "heartbeat": "AGENT_HEARTBEAT_PATH",
}


def prompt_layer_path(layer: str) -> Path:
    env_var = _PROMPT_ENV_VARS[layer]
    if env := os.getenv(env_var):
        return Path(env).expanduser().resolve()
    return prompts_dir() / _PROMPT_FILES[layer]


# ---------------------------------------------------------------------------
# First-run seeding (XDG mode only)
# ---------------------------------------------------------------------------

# Prompt layers that ship a per-language variant under `_defaults/prompts_<lang>/`.
# The base `_defaults/prompts/` set is English; only these files differ by language.
LANG_VARIANT_PROMPTS = ("SOUL.md",)


def _defaults_dir() -> Path | None:
    defaults = PACKAGE_ROOT / "_defaults"
    if defaults.is_dir():
        return defaults
    try:
        defaults = Path(str(importlib.resources.files("janus") / "_defaults"))
    except Exception:
        return None
    return defaults if defaults.is_dir() else None


def apply_prompt_language(home: Path, lang: str) -> None:
    """Switch the language-specific prompt layers in a home to ``lang``.

    English is the base set (``_defaults/prompts/``); other languages overlay
    their variant from ``_defaults/prompts_<lang>/``. Called after the onboarding
    language step so the agent's personality matches the chosen language.
    """
    defaults = _defaults_dir()
    if defaults is None:
        return
    code = (lang or "en").strip().lower()
    base = defaults / "prompts"
    variant = defaults / f"prompts_{code}"
    dest = home / "prompts"
    dest.mkdir(parents=True, exist_ok=True)
    for name in LANG_VARIANT_PROMPTS:
        src = variant / name if (variant / name).is_file() else base / name
        if src.is_file():
            shutil.copy2(src, dest / name)


def seed_defaults(home: Path) -> None:
    """Copy packaged defaults into a fresh JANUS_HOME. Never overwrites."""
    defaults = _defaults_dir()
    if defaults is None:
        return
    mapping = {
        defaults / "prompts": home / "prompts",
        defaults / "skills": home / "skills",
        defaults / "config": home / "config",
    }
    for src, dest in mapping.items():
        if not src.is_dir():
            continue
        dest.mkdir(parents=True, exist_ok=True)
        for item in src.iterdir():
            target = dest / item.name
            if not target.exists():
                shutil.copy2(item, target)
