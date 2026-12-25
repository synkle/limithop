"""Messages are written in English in the code. Other languages are dictionaries keyed by that text."""
from __future__ import annotations

import os

_table = None


def language() -> str:
    """LIMITHOP_LANG, then "lang" in the config, then the locale. Menu bars and hooks often run without a locale."""
    from .base import CONFIG, read_json
    cfg = read_json(CONFIG, {})  # May be anything while the user is editing it.
    raw = os.environ.get("LIMITHOP_LANG") or (cfg.get("lang") if isinstance(cfg, dict) else None)
    raw = raw or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "ko" if str(raw).lower().startswith("ko") else "en"


def L(text: str) -> str:
    global _table
    if _table is None:
        _table = {}
        if language() == "ko":
            from .ko import MESSAGES
            _table = MESSAGES
    return _table.get(text, text)
