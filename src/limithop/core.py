"""Usage cache, choice of the next stop, handoff memo."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .i18n import L
from .base import CACHE, SESSIONS, STATE_DIR, context_of, read_json, write_json
from .tools import tool_of

try:
    import fcntl
except ImportError:  # Windows only shows usage and settings. Overlapping lookups just leave the last value.
    fcntl = None

STALE = 3600        # Older values never trigger a warning or a switch.
BLOCK_FOR = 3600    # An account or model that really hit its limit is skipped for this long.
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|xox[a-z]-[A-Za-z0-9-]+|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{20,}[.\w-]*"
    r"|(?i:(?:password|passwd|secret|token|api[_-]?key|비밀번호|비번|암호)\s*[:=]?\s*)\S+)")


# ---------- usage ----------

def refresh(cfg: dict, max_age: int = 0) -> dict:
    """Look up every account in parallel. A failed one keeps its old values and is marked failed."""
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(STATE_DIR / "refresh.lock", "w") as lock:
        if fcntl:
            fcntl.flock(lock, fcntl.LOCK_EX)
        cache = read_json(CACHE, {}) or {}
        if max_age and cache.get("_at", 0) > time.time() - max_age:
            return cache

        def one(name):
            try:
                return tool_of(cfg, name).usage(cfg["accounts"][name]) or None
            except Exception:
                return None
        names = list(cfg["accounts"])
        with ThreadPoolExecutor(max(1, len(names))) as ex:
            for name, rows in zip(names, ex.map(one, names)):
                old = cache.get(name) or {}
                cache[name] = {"at": time.time(), "rows": rows, "failed": False} if rows else dict(old, failed=True)
        cache = {k: v for k, v in cache.items() if k in names}
        cache["_at"] = time.time()
        write_json(CACHE, cache)
        return cache


def refresh_later(max_age: int = 300) -> None:
    """Refresh in the background when stale, for setups without a menu bar."""
    if (read_json(CACHE, {}) or {}).get("_at", 0) > time.time() - max_age:
        return
    # Isolated like bin/limithop. An installed package is on the path already, and keeps its place behind the standard library.
    code = "import sys; p = sys.argv.pop(1); p in sys.path or sys.path.insert(0, p); from limithop.boot import start; sys.exit(start())"
    subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", "-c", code, str(Path(__file__).absolute().parents[1]),
                      "refresh", "--if-older", str(max_age)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                     env={k: v for k, v in os.environ.items() if k not in ("PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__")})


def usage(name: str, cache: dict | None = None) -> dict | None:
    e = ((read_json(CACHE, {}) if cache is None else cache) or {}).get(name)
    if not e or not e.get("rows"):
        return None
    rows = e["rows"]
    return {"main": max([r["used"] for r in rows if r["kind"] == "main"], default=0),
            "models": {r["name"]: r["used"] for r in rows if r["kind"] == "model"},
            "limits": rows, "age": int(time.time() - e["at"]), "failed": bool(e.get("failed"))}


def level(u: dict, model: str) -> tuple[int, str]:
    """(percent, name) of the limit this model will hit first."""
    best = (u["main"], L("overall limit"))
    for name, used in u["models"].items():
        if name.lower() in (model or "").lower() and used >= best[0]:
            best = (used, L("%s limit") % name)
    return best


# ---------- blocked accounts ----------

def mark_blocked(account: str, model: str, error: str) -> None:
    """Block only the model the error names, otherwise the whole account."""
    m = re.search(r"hit your (\S+) limit|keep using (\S+)", error or "")
    word = next((g for g in m.groups() if g), "").lower() if m else ""
    scope = word if word and word in (model or word).lower() and word not in ("session", "weekly", "usage") else "*"
    path = STATE_DIR / "blocked.json"
    data = {k: v for k, v in (read_json(path, {}) or {}).items() if v > time.time()}
    data["%s|%s" % (account, scope)] = time.time() + BLOCK_FOR
    write_json(path, data)


def is_blocked(account: str, model: str = "") -> bool:
    for k, until in (read_json(STATE_DIR / "blocked.json", {}) or {}).items():
        a, scope = k.rsplit("|", 1)
        if a == account and until > time.time() and (scope == "*" or (model and scope in model.lower())):
            return True
    return False


# ---------- next stop ----------

def _model_for(cfg: dict, account: str, u: dict) -> str | None:
    """Start on the fallback model when the target account has a model that is used up."""
    full = any(v >= cfg["switch"] for v in u["models"].values()) or any(is_blocked(account, m.lower()) for m in u["models"])
    return cfg["fallback_model"].get(cfg["accounts"][account]["tool"]) if full else None


def _same_account(cfg, account, model, cache, ceiling):
    fb = cfg["fallback_model"].get(cfg["accounts"][account]["tool"])
    u = usage(account, cache)
    if fb and u and u["age"] < STALE and fb.lower() not in (model or "").lower() and not is_blocked(account, fb) and level(u, fb)[0] < ceiling:
        return {"kind": "model", "account": account, "model": fb, "used": level(u, fb)[0],
                "label": L("Continue on the same account (%s) with %s") % (account, fb)}


def _account(cfg, name, cache, ceiling, kind, label):
    u = usage(name, cache)
    # Never send work to a logged-out account or one with stale numbers.
    if u and not u["failed"] and u["age"] < STALE and u["main"] < ceiling and not is_blocked(name) \
            and not tool_of(cfg, name).ready(cfg["accounts"][name]):
        return {"kind": kind, "account": name, "model": _model_for(cfg, name, u), "used": u["main"], "label": label}


def stops(cfg: dict, context: str | None, account: str, model: str, used: dict, also: str | None = None, ceiling: int | None = None):
    """Allowed stops with room, in the user's order. Never another account of the same tool.

    used maps each tool to the account this run started with, so coming back through another tool
    returns to the original account only. context belongs to the folder the run started in. If the session
    moved to a folder of another context (also), only stops allowed by both are considered.
    """
    cache, ceiling = read_json(CACHE, {}) or {}, ceiling or cfg["switch"]
    tool = cfg["accounts"][account]["tool"]
    for item in cfg["contexts"][context]["auto"] if context else ["model"]:
        if item == "model":
            opt = _same_account(cfg, account, model, cache, ceiling)
        else:
            t = cfg["accounts"][item]["tool"]
            if t == tool or (also and item not in cfg["contexts"][also]["auto"]):
                continue
            name = used.get(t, item)
            opt = _account(cfg, name, cache, ceiling, "tool", L("Hand over to %s") % name)
        if opt:
            yield opt


def auto_next(*args) -> dict | None:
    """Where to hop automatically: the first of stops()."""
    return next(stops(*args), None)


def would_loosen(run: dict, mode: str) -> bool:
    """Permissions tightened inside the session (plan mode, for example) would be lost on relaunch, so do not switch."""
    return mode == "plan" or bool(run.get("bypass") and mode not in ("", "bypassPermissions"))


def manual_options(cfg: dict, context: str | None, account: str | None, model: str = "") -> list[dict]:
    """Choices for the user: same account, then other tools, then other accounts of the same tool."""
    cache, accs = read_json(CACHE, {}) or {}, cfg["accounts"]
    tool = accs[account]["tool"] if account else None
    out = [_same_account(cfg, account, model, cache, 98)] if account else []
    allowed = cfg["contexts"][context]["accounts"] if context else list(accs)
    if context:
        allowed = list(dict.fromkeys(allowed + [x for x in cfg["contexts"][context]["auto"] if x != "model"]))
    names = [n for n in allowed if n != account]
    out += [_account(cfg, n, cache, 98, "tool", L("Hand over to %s") % n) for n in names if accs[n]["tool"] != tool]
    same = [_account(cfg, n, cache, 98, "account", L("Continue with another account, %s") % n) for n in names if accs[n]["tool"] == tool]
    return [o for o in out if o] + sorted((o for o in same if o), key=lambda o: o["used"])


# ---------- session state and handoff memo ----------

def session_file(tool: str, sid: str) -> Path:
    return SESSIONS / ("%s-%s.json" % (tool, re.sub(r"[^\w-]", "", sid)))


def mask(s: str) -> str:
    return SECRET.sub(L("[hidden]"), s)


def _git(cwd: str, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def write_handoff(cfg: dict, tool, cwd: str, sid: str, transcript: str, reason: str, home: str | None = None, ctx: str | None = None) -> Path:
    """home is the folder the run started in; it decides which context the memo belongs to, unless ctx names it."""
    r = tool.read(transcript)
    ctx = ctx or context_of(cfg, home or cwd)
    base = cfg["handoff_dir"].replace("{context}", ctx) if ctx else str(STATE_DIR / "handoff/unknown")
    folder = Path(os.path.expanduser(base))
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    name = re.sub(r"[^\w.-]+", "-", os.path.basename(cwd.rstrip("/"))) or "root"
    path = folder / ("%s-%s.md" % (name, re.sub(r"[^\w-]", "", sid)[:13]))
    parts = [L("# Handoff: %s") % name,
             L("- Saved: %s (%s)\n- Previous tool: %s\n- Folder: %s\n- Session: %s\n- Full transcript: %s") % (
                 time.strftime("%Y-%m-%d %H:%M"), reason, tool.name, cwd, sid, transcript),
             L("This memo was extracted by a script. The requests are the user's words. The answers are from the previous AI: check them against the current files."),
             L("## User requests (oldest first)")] + ["- " + mask(a[:700]).replace("\n", "\n  ") for a in r["asks"][-8:]]
    parts += [L("## Last answers (work in progress and what is left)")] + [mask(s[:2500]) for s in r["says"][-3:]]
    if _git(cwd, "rev-parse", "--is-inside-work-tree"):
        parts += [L("## Files"), L("Branch: %s") % _git(cwd, "branch", "--show-current"),
                  "```\n%s\n```" % (_git(cwd, "status", "--short")[:3000] or L("no changes")), "```\n%s\n```" % _git(cwd, "log", "--oneline", "-5")]
    tmp = path.with_suffix(".%d.tmp" % os.getpid())
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write("\n\n".join(parts) + "\n")
    os.replace(tmp, path)
    return path


def sessions_for(cfg: dict, cwd: str) -> list[dict]:
    """Recent sessions a person used in this folder, blocked ones first."""
    found = {}
    for name in cfg["accounts"]:
        t = tool_of(cfg, name)
        for sid, path in t.sessions(cfg["accounts"][name], cwd):
            if os.path.exists(path):
                found.setdefault((t.name, sid), (t, path))
    out = []
    for (tname, sid), (t, path) in sorted(found.items(), key=lambda x: os.path.getmtime(x[1][1]), reverse=True)[:60]:
        r = t.read(path)
        if r["asks"] and not r["unattended"]:
            st = read_json(session_file(tname, sid), {}) or {}
            out.append({"tool": tname, "sid": sid, "transcript": path, "last": mask(r["asks"][-1]).replace("\n", " ")[:60], "model": r["model"],
                        "at": os.path.getmtime(path), "account": st.get("account"), "blocked": bool(st.get("blocked"))})
            if len(out) == 8:
                break
    return sorted(out, key=lambda s: not s["blocked"])
