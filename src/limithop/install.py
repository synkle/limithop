"""Install and remove hooks. Other hooks stay untouched and originals are backed up first."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import site
import subprocess
import sysconfig
import time
import sys
from pathlib import Path

from .i18n import L
from .base import HOME, SESSIONS, STATE_DIR, read_json, real, write_json
from .boot import CODE
from .tools import REGISTRY, binary

EVENTS = {"claude": ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure"),
          "codex": ("SessionStart", "UserPromptSubmit", "Stop"),
          "agy": ("SessionStart", "PreInvocation", "Stop")}


def executable() -> Path:
    """The launcher of this checkout, through the link install.sh made if that link leads here.

    Hooks and menu bars run with a short PATH, so it is an absolute path.
    """
    own = Path(__file__).resolve().parents[2] / "bin/limithop"
    link = HOME / ".local/bin/limithop"  # Another install may have put its own command there.
    return link if link.exists() and link.resolve() == own else own


def invocation() -> list[str]:
    """What hooks, the MCP server, menu items and new sessions run.

    A checkout has bin/limithop, which starts Python isolated. The script that uv, pipx and pip make for a package
    does not (it follows PYTHONPATH, where an empty entry means the current folder), so start Python ourselves.
    """
    package = Path(__file__).resolve().parents[1]
    if (package.parent / "bin/limithop").exists():
        return [str(executable())]
    start = [sys.executable, "-I", "-B", "-X", "utf8"]  # Not resolved: that would leave the virtualenv.
    if sys.platform == "darwin" and sysconfig.get_config_var("PYTHONFRAMEWORK"):  # These are read even with -I.
        start = ["/usr/bin/env", "-u", "PYTHONEXECUTABLE", "-u", "__PYVENV_LAUNCHER__", *start]
    if package in {Path(p).resolve() for p in site.getsitepackages()}:
        return start + ["-m", "limithop"]
    return start + ["-c", CODE, str(Path(__file__).absolute().parents[1])]  # pip --user or --target


def command(tool: str) -> str:
    argv = invocation()
    if len(argv) == 1:  # Unchanged for a checkout.
        return '"%s" hook %s' % (argv[0], tool)
    if argv[-2:] == ["-m", "limithop"]:  # -m loads runpy before the cache is on, at every start on Apple's Python.
        argv[-2:] = ["-c", "import sys; from limithop.boot import start; sys.exit(start())"]
    return " ".join(map(shlex.quote, [*argv, "hook", tool]))


def same(a, b) -> bool:
    """True if two commands differ at most in the name of one and the same Python. An environment has several (python,
    python3) and uv starts limithop with another one after an upgrade than after the install."""
    if a == b:
        return True
    if not isinstance(a, str) or not isinstance(b, str):  # shlex would read None from standard input.
        return False
    try:
        x, y = shlex.split(a), shlex.split(b)
        if [" ".join(map(shlex.quote, w)) for w in (x, y)] != [a, b]:  # Not as command() writes it: a shell may read it otherwise.
            return False
        i, j = x.index("-I") - 1, y.index("-I") - 1
        return (i >= 0 and x[:i] + x[i + 1:] == y[:j] + y[j + 1:] and os.path.dirname(x[i]) == os.path.dirname(y[j])
                and real(x[i]) == real(y[j]))
    except ValueError:  # Not a command that starts Python itself, an open quote or a NUL.
        return False


def _same_entry(x, h: dict) -> bool:
    return isinstance(x, dict) and dict(x, command="") == dict(h, command="") and same(x.get("command"), h["command"])


def targets(cfg: dict) -> list[tuple[str, Path]]:
    out = {}
    for a in cfg["accounts"].values():
        t = REGISTRY[a["tool"]]
        p = {"claude": Path(t.home(a)) / "settings.json", "codex": Path(t.home(a)) / "hooks.json",
             "agy": HOME / ".gemini/config/hooks.json"}[t.name]
        out[(t.name, real(str(p)))] = None
    return [(t, Path(p)) for t, p in out]


# Only the forms limithop has written: "…/limithop" hook (a checkout, and every install up to 0.1.1) and the
# isolated start of a package. Another command that merely mentions limithop is the user's.
OURS = re.compile(r"""^"[^\n]*/limithop" hook (?:claude|codex|agy)$"""
                  r"""|from limithop\.boot import start; sys\.exit\(start\(\)\)'.* hook (?:claude|codex|agy)$""", re.S)


def _ours(h) -> bool:
    return isinstance(h, dict) and bool(OURS.search(str(h.get("command") or "")))


def strip(tool: str, data: dict) -> dict:
    if tool == "agy":
        return {k: v for k, v in data.items() if k != "limithop"}
    events = data.get("hooks")
    if not isinstance(events, dict):  # Nothing of ours in there. Whatever it is stays as it is.
        return data
    hooks = {}
    for ev, groups in events.items():
        if not isinstance(groups, list):
            hooks[ev] = groups
            continue
        kept = []
        for g in groups:
            inner = g.get("hooks") if isinstance(g, dict) else None
            if not isinstance(inner, list):
                kept.append(g)
                continue
            rest = [h for h in inner if not _ours(h)]
            if rest or not inner:
                kept.append(dict(g, hooks=rest))
        if kept:
            hooks[ev] = kept
    return dict(data, hooks=hooks)


def _current(tool: str, data: dict, h: dict) -> bool:
    """True if exactly our entries are there already, wherever they stand among other hooks."""
    if tool == "agy":
        own = data.get("limithop")
        return (isinstance(own, dict) and sorted(own) == sorted(EVENTS[tool])
                and all(isinstance(x, list) and len(x) == 1 and _same_entry(x[0], h) for x in own.values()))
    events = data.get("hooks")
    if not isinstance(events, dict):
        return False
    ours = [(ev, x) for ev, groups in events.items() if isinstance(groups, list)
            for g in groups if isinstance(g, dict) and isinstance(g.get("hooks"), list) for x in g["hooks"] if _ours(x)]
    return sorted(ev for ev, _ in ours) == sorted(EVENTS[tool]) and all(_same_entry(x, h) for _, x in ours)


def add(tool: str, data: dict) -> dict:
    h = {"type": "command", "command": command(tool), "timeout": 20}
    if _current(tool, data, h):
        return data  # Moving our entries behind hooks added later would rewrite the file, and Codex would ask for trust again.
    data = strip(tool, data)
    if tool == "agy":
        return dict(data, **{"limithop": {ev: [h] for ev in EVENTS[tool]}})
    events = data.get("hooks")
    if events is not None and not isinstance(events, dict):
        return data
    hooks = dict(events or {})
    for ev in EVENTS[tool]:
        if isinstance(hooks.get(ev, []), list):
            hooks[ev] = hooks.get(ev, []) + [{"hooks": [h]}]
    return dict(data, hooks=hooks)


def _read(tool: str, path: Path) -> tuple[str, dict, str]:
    """(text, settings, why the file has to be left alone)"""
    try:
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
        old = json.loads(raw) if raw.strip() else {}
    except ValueError:  # Also text that is not UTF-8.
        return "", {}, L("Skipped (invalid JSON): %s") % path
    if not isinstance(old, dict) or tool != "agy" and old.get("hooks") is not None and not isinstance(old["hooks"], dict):
        return raw, {}, L("Skipped (unexpected format): %s") % path
    return raw, old, ""


def pending(cfg: dict) -> list[Path]:
    """Hook files that init would write."""
    out = []
    for tool, path in targets(cfg):
        _, old, why = _read(tool, path)
        if not why and add(tool, old) != old:
            out.append(path)
    return out


def backup(path: Path, tag: str) -> None:
    b = STATE_DIR / "backup"
    b.mkdir(parents=True, exist_ok=True, mode=0o700)
    copy = b / ("%s-%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), tag, path.name))
    n = 1
    while copy.exists():
        copy, n = b / ("%s.%d" % (copy.name, n)), n + 1
    shutil.copy2(path, copy)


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
        raw, old, why = _read(tool, path)
        if why:
            done.append(why)
            continue
        new = add(tool, old) if install else strip(tool, old)
        if new == old:
            done.append(L("Unchanged: %s") % path)
            continue
        if raw:
            backup(path, tool)
        try:
            write_json(path, new, None)
        except OSError as e:
            done.append(L("Could not write (%s): %s") % (e.strerror, path))
            continue
        done.append("%s: %s" % (L("Hook added") if install else L("Hook removed"), path))
    return done


def _commands(x):
    """Every "command" anywhere in a hook file."""
    if isinstance(x, dict):
        if isinstance(x.get("command"), str):
            yield x["command"]
        x = list(x.values())
    for v in x if isinstance(x, list) else []:
        yield from _commands(v)


def installed(cfg: dict) -> dict:
    out = {}
    for tool, path in targets(cfg):
        want = command(tool)
        try:
            out[str(path)] = any(same(c, want) for c in _commands(json.loads(path.read_text(encoding="utf-8") or "{}")))
        except (OSError, ValueError):  # Missing or unreadable: doctor says so.
            out[str(path)] = False
    return out


def form() -> str:
    """How this hook was started. Codex keeps running the command it read when its session began, and the former command
    of a package was not isolated."""
    return command("codex") if sys.flags.isolated else "script"


def codex_hooks(cfg: dict) -> str:
    """"ran" if the hooks of every Codex profile have run since its hooks.json was written: Codex skips a new or changed
    hook until the user trusts it. Otherwise "stale", or "never" if no Codex hook has run at all."""
    files, now = list(SESSIONS.glob("codex-*.json")), command("codex")
    if not files:
        return "never"
    last, written = {}, {}  # account: when a hook of one of its sessions last ran, and the commands in its hook file
    for n, a in cfg["accounts"].items():
        if a["tool"] == "codex":
            written[n] = set(_commands(read_json(os.path.join(REGISTRY["codex"].home(a), "hooks.json"))))
    for f in files:
        data = read_json(f, {}) or {}
        form = data.get("form", now)  # Sessions saved by an earlier version do not say.
        # Exactly what is in the file: a session from before a rewrite still runs the former command, which was trusted.
        if form == now or form in written.get(data.get("account"), ()) and same(form, now):
            last[data.get("account")] = max(last.get(data.get("account"), 0), f.stat().st_mtime)
    for tool, path in targets(cfg):
        if tool == "codex":
            own = [last.get(n, 0) for n, a in cfg["accounts"].items()
                   if a["tool"] == tool and real(os.path.join(REGISTRY[tool].home(a), "hooks.json")) == str(path)]
            if not path.exists() or max(own) < path.stat().st_mtime:
                return "stale"
    return "ran"


def mcp(cfg: dict, install: bool) -> list[str]:
    """Register the MCP server with each tool's own command, once per profile."""
    done, marker = [], STATE_DIR / "mcp.json"
    if not install and not marker.exists():
        return done
    for tool, acc in {(a["tool"], REGISTRY[a["tool"]].home(a)): a for a in cfg["accounts"].values()}.items():
        t, scope = REGISTRY[tool[0]], ["-s", "user"] if tool[0] == "claude" else []
        argv = invocation()
        sep = [] if t.name == "agy" and len(argv) == 1 else ["--"]  # agy needs it before arguments that start with -

        def call(*args):
            try:
                return subprocess.run([binary(t.name) or t.name, "mcp", *args], env=t.clean_env(acc), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, timeout=60).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        ok = call("remove", *scope, "limithop")  # Claude refuses to add a name twice.
        if install:
            ok = call("add", *scope, "limithop", *sep, *argv, "mcp")
        done.append("%s: %s (%s)" % ((L("MCP server added") if install else L("MCP server removed")) if ok else L("MCP server unchanged"), t.name, tool[1]))
    if install:
        write_json(marker, True)
    else:
        marker.unlink()
    return done
