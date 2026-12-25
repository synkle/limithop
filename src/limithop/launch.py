"""Open a new session of an account in a terminal app, and the folders to offer for it."""
from __future__ import annotations

import contextlib
import os
import re
import shlex
import subprocess
import time
import unicodedata
from pathlib import Path

from .i18n import L
from .base import HOME, SESSIONS, STATE_DIR, ConfigError, context_of, read_json, real
from .install import invocation
from .tools import binary, tool_of

BUILTIN = ("iterm", "herdr", "terminal")  # Also the order of the automatic choice.
APPS = {"iterm": "iTerm.app", "terminal": "Terminal.app"}
APP_DIRS = ("/Applications", str(HOME / "Applications"), "/System/Applications/Utilities")
SHOWN = 5      # Recent folders per account.
BUDGET = 0.2   # Seconds spent reading session records, so the menu stays quick.
THROWAWAY = ("/private/tmp", "/private/var/folders", "/tmp", str(HOME / "Library"))  # Scratch folders of tools and apps.


BIDI = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"  # They reorder what is shown.


def control(c: str) -> bool:
    """A character that could start a new menu line, act as a key press or disguise a name. Joiners (emoji, ZWNJ) are fine."""
    return unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in BIDI


def _installed(name: str) -> bool:
    if name == "herdr":
        return bool(binary("hc"))
    return any(os.path.isdir(os.path.join(d, APPS[name])) for d in APP_DIRS)


def available(cfg: dict) -> list[str]:
    found = [n for n in BUILTIN if n in cfg["launchers"] or _installed(n)]
    return found + [n for n in cfg["launchers"] if n not in BUILTIN]


def default(cfg: dict) -> str | None:
    return cfg["launcher"] or next(iter(available(cfg)), None)


def _applescript(s: str) -> str:
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


def commands(cfg: dict, name: str, account: str, cwd: str) -> list:
    """What to run for this launcher: argument lists, or one shell line for a user's own template."""
    cmd = "cd %s && %s" % (shlex.quote(cwd), " ".join(map(shlex.quote, [*invocation(), "run", account])))
    template = cfg["launchers"].get(name)
    if template:
        values = {"cmd": cmd, "cwd": cwd, "account": account}
        return [re.sub(r"\{(cmd|cwd|account)\}", lambda m: shlex.quote(values[m.group(1)]), template)]
    if name == "herdr":
        shell = os.environ.get("SHELL") or "/bin/zsh"
        return [[binary("hc") or "hc", "run", "--cwd", cwd, "--bg", "--no-parent", "--", shell, "-lic", cmd],
                ["open", "-a", "Herdr"]]
    if name == "iterm":
        lines = ['tell application "iTerm"', "set w to (create window with default profile)",
                 "tell current session of w to write text %s" % _applescript(cmd), "activate", "end tell"]
    else:
        lines = ['tell application "Terminal"', "do script %s" % _applescript(cmd), "activate", "end tell"]
    return [["osascript", *(x for line in lines for x in ("-e", line))]]


def open_session(cfg: dict, account: str, cwd: str, name: str | None = None) -> None:
    if account not in cfg["accounts"]:
        raise ConfigError(L("Unknown account: %s (available: %s)") % (account, ", ".join(cfg["accounts"])))
    cwd = os.path.abspath(os.path.expanduser(cwd))
    if not os.path.isdir(cwd):
        raise ConfigError(L("No such folder: %s") % cwd)
    if any(map(control, cwd)):  # The terminal would read them as keys.
        raise ConfigError(L("Cannot open a folder with control characters in its name: %s") % ascii(cwd))
    name, names = name or default(cfg), available(cfg)
    if name not in names:
        raise ConfigError(L("Cannot open with %s (available: %s)") % (name or "-", ", ".join(names) or "-"))
    first, *rest = commands(cfg, name, account, cwd)
    try:
        if isinstance(first, str):
            p = subprocess.Popen(first, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                code, err = p.wait(10), ""
            except subprocess.TimeoutExpired:
                return  # Some terminals stay in the foreground until their window is closed.
        else:
            r = subprocess.run(first, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            code, err = r.returncode, r.stderr.strip()
        if code:
            raise ConfigError(L("Could not open with %s: %s") % (name, err or "exit %d" % code))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ConfigError(L("Could not open with %s: %s") % (name, e))
    for argv in rest:  # Only brings the app to the front; the session is already running.
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)


def recent(cfg: dict) -> dict[str, list[str]]:
    """Folders each account worked in, newest first.

    What the hooks saved names the account. The tools' own records fill the rest, but accounts that share
    them get no folder of a context they do not belong to.
    """
    end = time.monotonic() + BUDGET
    usable: dict = {}
    skip = [real(p) for p in (*THROWAWAY, str(STATE_DIR))]

    def ok(folder):
        if folder not in usable:
            path = real(folder)
            usable[folder] = os.path.isdir(folder) and path not in ("/", real(str(HOME))) and not any(c in '"|' or control(c) for c in folder) \
                and not any(path == p or path.startswith(p + os.sep) for p in skip)
        return usable[folder]

    own: dict = {}
    states = []
    for p in SESSIONS.glob("*.json"):
        try:
            states.append((p.stat().st_mtime, str(p)))
        except OSError:
            pass
    for at, p in sorted(states, reverse=True)[:300]:
        s = read_json(p, {}) or {}
        folders = own.setdefault(s.get("account"), {})
        if s.get("cwd") and len(folders) < SHOWN and ok(s["cwd"]):
            folders.setdefault(s["cwd"], at)

    stores = {n: (tool_of(cfg, n).name, tool_of(cfg, n).store(a)) for n, a in cfg["accounts"].items()}
    records: dict = {}
    for n, key in stores.items():
        if key in records:
            continue
        found = records[key] = {}
        for at, folder in tool_of(cfg, n).folders(cfg["accounts"][n]):
            if ok(folder):
                found.setdefault(folder, at)
            if time.monotonic() > end:
                break

    out = {}
    for n, key in stores.items():
        picked, shared = dict(own.get(n, {})), list(stores.values()).count(key) > 1
        for folder, at in records[key].items():
            ctx = context_of(cfg, folder)
            c = cfg["contexts"].get(ctx) if ctx else None
            if not shared:
                picked[folder] = max(at, picked.get(folder, 0))
            elif len(picked) < SHOWN and (not c or n in c["accounts"] + c["auto"]):
                picked.setdefault(folder, at)
        out[n] = sorted(picked, key=picked.get, reverse=True)[:SHOWN]
    return out


def short(folder: str) -> str:
    home = str(HOME)
    return "~" + folder[len(home):] if folder == home or folder.startswith(home + os.sep) else folder
