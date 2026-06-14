import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from janus.paths import cli_config_dir

CONFIG_DIR = cli_config_dir()
CONFIG_PATH = CONFIG_DIR / "config.json"
HISTORY_PATH = CONFIG_DIR / "history.txt"

_LEGACY_CONFIG_DIR = Path.home() / ".config" / "agentify-assistant"


def _migrate_legacy_config() -> None:
    """One-time copy from ~/.config/agentify-assistant to ~/.config/janus."""
    if CONFIG_PATH.exists() or not (_LEGACY_CONFIG_DIR / "config.json").exists():
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_LEGACY_CONFIG_DIR / "config.json", CONFIG_PATH)
        legacy_history = _LEGACY_CONFIG_DIR / "history.txt"
        if legacy_history.exists() and not HISTORY_PATH.exists():
            shutil.copy2(legacy_history, HISTORY_PATH)
    except Exception:
        pass

def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}

def _default_config() -> Dict[str, Any]:
    return {
        "host": "127.0.0.1",
        "port": 8787,
        "user_id": "cli_user",
        "session_id": "cli_session",
        "stream": _env_bool("AGENT_CLI_STREAM_DEFAULT", True),
        "auto_approve": False,
        "default_scopes": [],
        "lang": "",
    }

def _load_config() -> Dict[str, Any]:
    _migrate_legacy_config()
    config = _default_config()
    if not CONFIG_PATH.exists():
        return config
    try:
        loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            config.update(loaded)
    except Exception:
        pass
    return config

def _save_config(config: Dict[str, Any]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(config, ensure_ascii=True, indent=2), encoding="utf-8")

def _read_env_file_var(var_name: str, env_path: Path) -> Optional[str]:
    if not env_path.exists():
        return None
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() != var_name:
                continue
            val = value.strip().strip('"').strip("'")
            return val if val else None
    except Exception:
        return None
    return None
