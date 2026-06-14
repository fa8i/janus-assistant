from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Optional


class AgentSettingsStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def _read_all_unlocked(self) -> Dict[str, Any]:
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            return {}
        return {}

    def _write_all_unlocked(self, payload: Dict[str, Any]) -> None:
        self._path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")

    def all(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._read_all_unlocked())

    def get(self, key: str, default: Optional[Any] = None) -> Any:
        with self._lock:
            values = self._read_all_unlocked()
            return values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            values = self._read_all_unlocked()
            values[str(key)] = value
            self._write_all_unlocked(values)
