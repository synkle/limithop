"""Install and remove hooks. Other hooks stay untouched and originals are backed up first."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import sys
from pathlib import Path

from .i18n import L
from .base import HOME, STATE_DIR, read_json, real, write_json
from .tools import REGISTRY, binary

EVENTS = {"claude": ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure"),
          "codex": ("SessionStart", "UserPromptSubmit", "Stop"),
          "agy": ("SessionStart", "PreInvocation", "Stop")}


def executable() -> Path:
    """Hooks and menu bars run with a short PATH, so use an absolute path."""
    exe = HOME / ".local/bin/limithop"
    for p in (exe, Path(sys.executable).parent / "limithop"):  # install.sh, uv and pipx; a plain virtualenv
        if p.exists():
            return p
    return Path(__file__).resolve().parents[2] / "bin/limithop"


def command(tool: str) -> str:
    return '"%s" hook %s' % (executable(), tool)


def targets(cfg: dict) -> list[tuple[str, Path]]:
    out = {}
    for a in cfg["accounts"].values():
        t = REGISTRY[a["tool"]]
        p = {"claude": Path(t.home(a)) / "settings.json", "codex": Path(t.home(a)) / "hooks.json",
             "agy": HOME / ".gemini/config/hooks.json"}[t.name]
        out[(t.name, real(str(p)))] = None
    return [(t, Path(p)) for t, p in out]


def _ours(h) -> bool:
    c = h.get("command", "") if isinstance(h, dict) else ""
    return "limithop" in c and " hook " in c


def strip(tool: str, data: dict) -> dict:
    if tool == "agy":
        return {k: v for k, v in data.items() if k != "limithop"}
    hooks = {}
    for ev, groups in (data.get("hooks") or {}).items():
        kept = []
        for g in groups:
            rest = [h for h in g.get("hooks", []) if not _ours(h)]
            if rest or not g.get("hooks"):
                kept.append(dict(g, hooks=rest) if "hooks" in g else g)
        if kept:
            hooks[ev] = kept
    out = {k: v for k, v in data.items() if k != "hooks"}
    return dict(out, hooks=hooks) if hooks or "hooks" in data else out


def add(tool: str, data: dict) -> dict:
    data, h = strip(tool, data), {"type": "command", "command": command(tool), "timeout": 20}
    if tool == "agy":
        return dict(data, **{"limithop": {ev: [h] for ev in EVENTS[tool]}})
    hooks = dict(data.get("hooks") or {})
    for ev in EVENTS[tool]:
        hooks[ev] = hooks.get(ev, []) + [{"hooks": [h]}]
    return dict(data, hooks=hooks)


def apply(cfg: dict, install: bool) -> list[str]:
    done = []
    if install:  # Share first: creating the hook file before that would cut a separate profile off from the main settings.
        for a in cfg["accounts"].values():
            if a["tool"] == "claude":
                REGISTRY["claude"].share(a)
    known = {tuple(x) for x in read_json(STATE_DIR / "installed.json", []) or []}
    places = {(t, str(p)) for t, p in targets(cfg)}
    if not install:  # Also look at default locations and accounts that were dropped from the config.
        places |= known | {(t, str(p)) for t, p in targets({"accounts": {t: {"tool": t} for t in EVENTS}})}
    else:
        write_json(STATE_DIR / "installed.json", sorted(known | places))
    for tool, path in ((t, Path(p)) for t, p in sorted(places)):
        if not install and not path.exists():
            continue
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
        try:
            old = json.loads(raw) if raw.strip() else {}
        except ValueError:
            done.append(L("Skipped (invalid JSON): %s") % path)
            continue
        new = add(tool, old) if install else strip(tool, old)
        if new == old:
            done.append(L("Unchanged: %s") % path)
            continue
        if raw:
            b = STATE_DIR / "backup"
            b.mkdir(parents=True, exist_ok=True, mode=0o700)
            copy = b / ("%s-%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), tool, path.name))
            n = 1
            while copy.exists():
                copy, n = b / ("%s.%d" % (copy.name, n)), n + 1
            shutil.copy2(path, copy)
        try:
            write_json(path, new, None)
        except OSError as e:
            done.append(L("Could not write (%s): %s") % (e.strerror, path))
            continue
        done.append("%s: %s" % (L("Hook added") if install else L("Hook removed"), path))
    return done


def installed(cfg: dict) -> dict:
    out = {}
    for tool, path in targets(cfg):
        out[str(path)] = path.exists() and command(tool) in json.dumps(json.loads(path.read_text() or "{}"), ensure_ascii=False).replace('\\"', '"')
    return out


def mcp(cfg: dict, install: bool) -> list[str]:
    """Register the MCP server with each tool's own command, once per profile."""
    done, marker = [], STATE_DIR / "mcp.json"
    if not install and not marker.exists():
        return done
    for tool, acc in {(a["tool"], REGISTRY[a["tool"]].home(a)): a for a in cfg["accounts"].values()}.items():
        t, scope = REGISTRY[tool[0]], ["-s", "user"] if tool[0] == "claude" else []
        sep = [] if t.name == "agy" else ["--"]

        def call(*args):
            try:
                return subprocess.run([binary(t.name) or t.name, "mcp", *args], env=t.clean_env(acc), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=60).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        ok = call("remove", *scope, "limithop")  # Claude refuses to add a name twice.
        if install:
            ok = call("add", *scope, "limithop", *sep, str(executable()), "mcp")
        done.append("%s: %s (%s)" % ((L("MCP server added") if install else L("MCP server removed")) if ok else L("MCP server unchanged"), t.name, tool[1]))
    if install:
        write_json(marker, True)
    else:
        marker.unlink()
    return done
