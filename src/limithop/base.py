"""Paths, config and JSON files. Standard library only; runs on Python 3.9."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from .i18n import L

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("LIMITHOP_CONFIG_DIR", HOME / ".config/limithop"))
STATE_DIR = Path(os.environ.get("LIMITHOP_STATE_DIR", HOME / ".local/state/limithop"))
CONFIG = CONFIG_DIR / "config.json"
CACHE = STATE_DIR / "usage.json"
SESSIONS = STATE_DIR / "sessions"
RUNS = STATE_DIR / "runs"
TOOLS = ("claude", "codex", "agy")
MENUBAR = ("numbers", "logo", "both")
DEFAULTS = {"menubar": "numbers", "warn": 80, "switch": 90, "auto_switch": True, "countdown": 10,
            "fallback_model": {"claude": "opus"}, "launcher": "", "launchers": {}, "handoff_dir": str(STATE_DIR / "handoff/{context}"), "contexts": {}}


class ConfigError(Exception):
    pass


def real(p: str) -> str:
    return os.path.realpath(os.path.expanduser(p))


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data, mode: int | None = 0o600) -> None:
    """Atomic write. Follows symlinks and replaces the real file. mode=None keeps the existing permissions."""
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix="." + target.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        os.unlink(tmp)
        raise


def validate(raw: dict) -> dict:
    cfg = dict(DEFAULTS, **raw)
    if cfg["menubar"] not in MENUBAR:
        raise ConfigError(L("menubar must be one of %s.") % ", ".join(MENUBAR))
    acc = cfg.get("accounts")
    if not isinstance(acc, dict) or not acc:
        raise ConfigError(L("accounts needs at least one account."))
    for name, a in acc.items():
        if not name.replace("-", "").replace("_", "").isalnum() or name == "model":
            raise ConfigError(L("Account names may only use letters, digits, - and _, and cannot be 'model': %s") % name)
        if a.get("tool") not in TOOLS:
            raise ConfigError(L("%s: tool must be one of %s.") % (name, ", ".join(TOOLS)))
    own = cfg["launchers"]
    if not isinstance(own, dict) or not all(n.replace("-", "").replace("_", "").isalnum() and isinstance(v, str) and v for n, v in own.items()):
        raise ConfigError(L("launchers maps a name (letters, digits, - and _) to a command."))
    if cfg["launcher"] not in ("", "iterm", "herdr", "terminal", *own):
        raise ConfigError(L("Unknown launcher: %s") % cfg["launcher"])
    if not 0 < cfg["warn"] <= cfg["switch"] <= 100:
        raise ConfigError(L("Thresholds must satisfy 0 < warn <= switch <= 100."))
    for name, c in cfg["contexts"].items():
        c.setdefault("label", name)
        c.setdefault("paths", [])
        c.setdefault("accounts", [])
        c.setdefault("auto", ["model"])
        unknown = [x for x in c["accounts"] + [x for x in c["auto"] if x != "model"] if x not in acc]
        if unknown:
            raise ConfigError(L("%s: unknown account: %s") % (name, ", ".join(unknown)))
        tools = [acc[x]["tool"] for x in c["auto"] if x != "model"]
        if len(tools) != len(set(tools)):
            # Rotating accounts of one service to dodge its limits is refused on purpose (see README).
            raise ConfigError(L("%s: auto may list only one account per tool. Pick another account of the same tool yourself with limithop next.") % name)
    return cfg


def load() -> dict:
    if not CONFIG.exists():
        raise ConfigError(L("No config yet. Run limithop init first."))
    try:
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ConfigError(L("%s is not valid JSON: %s") % (CONFIG, e))
    return validate(raw)


def context_of(cfg: dict, cwd: str) -> str | None:
    """Context whose folder is the longest match, or None. Never guesses."""
    cwd, best = real(cwd), (0, None)
    for name, c in cfg["contexts"].items():
        for p in map(real, c["paths"]):
            if (cwd == p or cwd.startswith(p.rstrip("/") + "/")) and len(p) > best[0]:
                best = (len(p), name)
    return best[1]


def notify(title: str, body: str) -> None:
    if os.environ.get("LIMITHOP_NO_NOTIFY"):
        return
    if sys.platform == "darwin":
        cmd = ["osascript", "-e", "on run a", "-e", "display notification (item 2 of a) with title (item 1 of a)",
               "-e", "end run", title, body]
    else:
        cmd = ["notify-send", title, body]
    try:
        subprocess.run(cmd, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass  # Servers without notifications still get everything else.
