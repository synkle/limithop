"""Config changes shared by the menu bar, tray and command line. Only validated values are saved."""
from __future__ import annotations

import copy
import json

from .i18n import L, language
from .base import CONFIG, MENUBAR, OFF, ON, SESSIONS, ConfigError, load, read_json, validate, write_json


COMPANY = {"claude": "Anthropic", "codex": "OpenAI", "agy": "Google"}  # Who receives the work handed to a tool.


def _bool(v: str) -> bool:
    if v.lower() not in ON + OFF:
        raise ConfigError(L("Use on or off: %s") % v)
    return v.lower() in ON


def choices(cfg: dict, context: str) -> list[str]:
    """Possible automatic stops for a context: another model, its accounts, and tools other than Claude."""
    c = cfg["contexts"][context]
    others = [n for n, a in cfg["accounts"].items() if a["tool"] != "claude"]
    return list(dict.fromkeys(["model", *c["auto"], *others, *c["accounts"]]))


def apply(raw: dict, key: str, value: str) -> dict:
    """auto_switch on|off, warn 80, switch 90, countdown 10, menubar numbers|logo|both, launcher <name>, auto.<context>.<account|model> on|off"""
    raw = copy.deepcopy(raw)
    if key == "auto_switch":
        raw[key] = _bool(value)
    elif key in ("warn", "switch", "countdown"):
        if not value.isdigit():
            raise ConfigError(L("%s must be a number: %s") % (key, value))
        raw[key] = int(value)
        # If moving one threshold breaks the order, pull the other along.
        warn, switch = raw.get("warn", 80), raw.get("switch", 90)
        if key == "warn" and switch < warn:
            raw["switch"] = warn
        if key == "switch" and warn > switch:
            raw["warn"] = switch
    elif key == "menubar":
        if value not in MENUBAR:
            raise ConfigError(L("menubar must be one of %s.") % ", ".join(MENUBAR))
        raw[key] = value
    elif key == "launcher":
        raw[key] = value  # validate() below rejects unknown names.
    elif key.startswith("auto."):
        context, _, item = key[5:].rpartition(".")
        cfg = validate(copy.deepcopy(raw))
        if not cfg["contexts"]:
            raise ConfigError(L("There is no context yet. Run limithop init: it asks which tool may continue your work, and in which folders."))
        if context not in cfg["contexts"] or item not in choices(cfg, context):
            raise ConfigError(L("Unknown key: %s") % key)
        tool = cfg["accounts"][item]["tool"] if item != "model" else None
        # Only one account per tool is allowed, so turning one on replaces the other.
        auto = [x for x in cfg["contexts"][context]["auto"] if x != item and not (
            _bool(value) and tool and x != "model" and cfg["accounts"][x]["tool"] == tool)]
        if _bool(value):
            auto = ["model", *auto] if item == "model" else [*auto, item]
        raw["contexts"][context]["auto"] = auto
    else:
        raise ConfigError(L("This key cannot be changed: %s") % key)
    validate(copy.deepcopy(raw))
    return raw


def change(key: str, value: str) -> None:
    load()  # Report a broken config here instead of overwriting it.
    write_json(CONFIG, apply(json.loads(CONFIG.read_text(encoding="utf-8")), key, value), None)


def view(cfg: dict) -> dict:
    return {"path": str(CONFIG), "lang": language(), "auto_switch": cfg["auto_switch"], "warn": cfg["warn"], "switch": cfg["switch"], "countdown": cfg["countdown"], "launcher": cfg["launcher"],
            "contexts": [{"name": n, "label": c["label"], "auto": c["auto"],
                          "choices": [{"id": x, "label": choice_label(cfg, x)} for x in choices(cfg, n)]} for n, c in cfg["contexts"].items()]}


def choice_label(cfg: dict, item: str) -> str:
    if item == "model":
        return L("Another model on the same account")
    tool = cfg["accounts"][item]["tool"]
    return L("%s (sends your work to %s)") % (item, COMPANY[tool])


def last_account(cfg: dict) -> str | None:
    """Most recently used account, for the Windows tray that can show only one number."""
    files = sorted(SESSIONS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if SESSIONS.is_dir() else []
    for f in files[:20]:
        a = (read_json(f, {}) or {}).get("account")
        if a in cfg["accounts"]:
            return a
    return None
