"""Tiny bilingual (EN/ES) helper for user-facing strings.

Usage: ``t("Runtime is up", "El runtime está activo")``. Both translations
live at the call site, so there is no key catalog to drift out of sync.
Technical identifiers, commands and log lines stay in English.

Language resolution order: JANUS_LANG env var > value passed to
``set_lang`` (CLI config / onboarding choice) > system locale > English.
"""

from __future__ import annotations

import locale
import os
from typing import Optional

SUPPORTED_LANGS = ("en", "es")

_configured_lang: Optional[str] = None


def _normalize(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    code = value.strip().lower().replace("-", "_").split("_")[0].split(".")[0]
    return code if code in SUPPORTED_LANGS else None


def set_lang(lang: Optional[str]) -> None:
    """Set the preferred language (typically from CLI config)."""
    global _configured_lang
    _configured_lang = _normalize(lang)


def get_lang() -> str:
    env_lang = _normalize(os.getenv("JANUS_LANG"))
    if env_lang:
        return env_lang
    if _configured_lang:
        return _configured_lang
    try:
        loc = locale.getlocale()[0] or os.getenv("LANG", "")
    except Exception:
        loc = os.getenv("LANG", "")
    return _normalize(loc) or "en"


def t(en: str, es: Optional[str] = None, **fmt: object) -> str:
    """Return the string in the active language, formatted with ``fmt``."""
    text = es if (es and get_lang() == "es") else en
    if fmt:
        try:
            return text.format(**fmt)
        except (KeyError, IndexError):
            return text
    return text
