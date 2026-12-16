"""Called by the tools' hooks: warns, writes the memo and, under limithop run, asks for a switch."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from .i18n import L
from .base import context_of, load, notify, read_json, real, write_json
from .core import STALE, auto_next, is_blocked, level, mark_blocked, refresh_later, session_file, usage, would_loosen, write_handoff
from .tools import REGISTRY


def _run_dir() -> Path | None:
    d = os.environ.get("LIMITHOP_RUN")
    return Path(d) if d and (Path(d) / "run.json").exists() else None


def _processes() -> dict:
    """{pid: (parent pid, is an AI tool)}. Uses the first word of the arguments because the executable may be named after a version (claude/versions/2.1.x)."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,args="], capture_output=True, text=True, errors="replace", timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    table = {}
    for line in out.splitlines():
        f = line.split(None, 3)
        if len(f) > 2:
            table[int(f[0])] = (int(f[1]), os.path.basename(f[2]) in REGISTRY or "/claude/versions/" in f[2])
    return table


def _direct(child: int, pid: int | None = None, table: dict | None = None) -> bool:
    """True if this hook was called directly by the tool we launched. Another AI tool in between means a nested session."""
    table = _processes() if table is None else table
    pid, seen = pid or os.getppid(), 0
    while pid in table and pid > 1:
        seen += table[pid][1]
        if pid == child:
            return seen <= 1
        pid = table[pid][0]
    return False


def _child(d: Path) -> int:
    """A hook can fire just before the supervisor has written the child pid, so wait briefly."""
    for _ in range(20):
        c = read_json(d / "child.json", {}) or {}
        if c.get("launch") == (read_json(d / "run.json", {}) or {}).get("launch"):
            return c["pid"]
        time.sleep(0.05)
    return 0


def _supervised(tool: str, ev: dict) -> tuple[Path, dict] | None:
    """Return the run only for the very session we launched. Nested AI sessions are excluded."""
    d = _run_dir()
    run = read_json(d / "run.json", {}) if d else {}
    if not d or run.get("tool") != tool or not _direct(_child(d)):
        return None
    s = read_json(d / "session.json", {}) or {}
    moved = ev["type"] == "start" and ev["source"] in ("clear", "resume", "compact")
    if s.get("launch") != run["launch"] or moved:
        s = {"launch": run["launch"], "sid": ev["sid"]}
    if s["sid"] != ev["sid"]:
        return None
    s.update(transcript=ev["transcript"] or s.get("transcript", ""), cwd=ev["cwd"] or s.get("cwd"), mode=ev["mode"] or s.get("mode", ""))
    write_json(d / "session.json", s)
    return d, run


def _account(cfg, tool, ev, sup) -> str | None:
    if sup:
        return sup[1]["account"]
    t = REGISTRY[tool]
    return next((n for n, a in cfg["accounts"].items() if a["tool"] == tool and t.home(a) == real(ev["home"])), None)


def _asked(sup) -> dict | None:
    """Take the hop the user asked for through the MCP server. A new prompt before the answer ended drops it."""
    if not sup or not (sup[0] / "asked.json").exists():
        return None
    a = read_json(sup[0] / "asked.json", {}) or {}
    (sup[0] / "asked.json").unlink()
    return a if a.get("launch") == sup[1]["launch"] else None


def handle(tool: str, payload: dict) -> dict | None:
    cfg, t = load(), REGISTRY[tool]
    ev = t.event(payload)
    if not ev["type"] or not ev["sid"] or ev["unattended"]:
        return None
    if ev["type"] == "stop" and not (_run_dir() and (_run_dir() / "asked.json").exists()):
        return None  # Runs after every answer, so leave early.
    info = t.read(ev["transcript"])
    if info["unattended"]:
        return None
    sup = _supervised(tool, ev)
    acc = _account(cfg, tool, ev, sup)
    if not acc:
        return None
    cwd = ev["cwd"] or os.getcwd()
    asked = _asked(sup) if ev["type"] in ("stop", "prompt") else None
    if ev["type"] == "stop":
        if asked:
            write_json(sup[0] / "request.json", {"option": asked["option"], "reason": L("You asked to hop."), "prompt": asked["prompt"], "hit": False, "asked": True,
                                                 "model": ev["model"] or info["model"], "sid": ev["sid"], "cwd": cwd, "transcript": ev["transcript"]})
        return None
    path = session_file(tool, ev["sid"])
    st = read_json(path, {}) or {}
    size = os.path.getsize(ev["transcript"]) if ev["transcript"] and os.path.exists(ev["transcript"]) else 0
    if ev["type"] == "start" and ev["source"] != "compact":
        # A resumed transcript still holds the previous model. Only trust answers after this point.
        st.update(mark=size, start_model=ev["model"] or (sup[1].get("model") if sup else "") or "")
    since = t.model_since(ev["transcript"], st["mark"]) if "mark" in st else ""
    model = ev["model"] or since or st.get("start_model") or info["model"]
    st.update(tool=tool, sid=ev["sid"], cwd=cwd, transcript=ev["transcript"], account=acc, at=time.time())
    home = sup[1]["cwd"] if sup else cwd
    ctx = context_of(cfg, home)
    refresh_later()

    def request(reason, prompt, hit):
        """Tell the supervisor where to go and what to send there. False if there is nowhere to go."""
        if not sup or not cfg["auto_switch"] or sup[1].get("declined") or (sup[0] / "request.json").exists():
            return False
        if would_loosen(sup[1], (read_json(sup[0] / "session.json", {}) or {}).get("mode", "")):
            return False
        opt = auto_next(cfg, ctx, acc, model, sup[1]["used"], context_of(cfg, cwd))
        if not opt:
            return False
        write_json(sup[0] / "request.json", {"option": opt, "reason": reason, "prompt": prompt, "hit": hit, "model": model, "sid": ev["sid"],
                                             "cwd": cwd, "transcript": ev["transcript"], "handoff": st.get("handoff")})
        return True

    if ev["type"] == "limit":
        mark_blocked(acc, model, ev["error"])
        st.update(blocked=True, handoff=str(write_handoff(cfg, t, cwd, ev["sid"], ev["transcript"], L("limit reached"), home)))
        write_json(path, st)
        if not request(L("%s hit its limit.") % acc, "", True):
            notify(L("AI limit reached: ") + os.path.basename(cwd), L("Handoff memo saved. Run limithop next in that folder."))
        return None

    u = usage(acc)
    fresh = u is not None and u["age"] < STALE
    if ev["type"] == "start":
        write_json(path, st)
        msgs = []
        if ctx and ev["source"] != "compact":
            c = cfg["contexts"][ctx]
            if c["accounts"] and acc not in c["accounts"] and acc not in c["auto"]:
                msgs.append(L("This folder is for %s but the current account is %s. Matching accounts: %s") % (c["label"], acc, ", ".join(c["accounts"])))
        if fresh and ev["source"] != "compact":
            msgs += [L("%s: %s %d%% used.") % (acc, n, v) for n, v in [(L("overall limit"), u["main"]), *u["models"].items()] if v >= cfg["warn"]]
        return t.message(" ".join(msgs)) if msgs else None

    # A new prompt.
    used, name = level(u, model) if fresh else (0, "")
    if is_blocked(acc, model):
        used, name = 100, name or L("limit")
    told = st.get("told", 0)
    msg = None
    if used < cfg["warn"]:
        st.update(told=0, blocked=False)
    else:
        if used >= cfg["switch"]:
            st["handoff"] = str(write_handoff(cfg, t, cwd, ev["sid"], ev["transcript"], "%s %d%%" % (name, used), home))
            # Commands (/…), automatic notices (<…>) and images cannot be moved as they are, so this prompt stays.
            if ev["prompt"] and not ev["prompt"].startswith(("/", "<", "!")) and not ev["attachments"]:
                if request(L("%s: %s %d%% used.") % (acc, name, used), ev["prompt"], False):
                    write_json(path, st)
                    return t.block(L("%s: %s %d%% used. Moving this prompt to another model or tool.") % (acc, name, used))
            if told < cfg["switch"]:
                msg = L("%s: %s %d%% used. Handoff memo saved and kept up to date: %s  If you get stuck, run limithop next.") % (acc, name, used, st["handoff"])
        elif told < cfg["warn"]:
            msg = L("%s: %s %d%% used. From %d%% on, work is moved or a handoff memo is kept.") % (acc, name, used, cfg["switch"])
        st["told"] = max(told, cfg["switch"] if used >= cfg["switch"] else cfg["warn"])
    write_json(path, st)
    if msg:
        notify(L("AI usage: ") + os.path.basename(cwd), msg)
        return t.message(msg)
    return None
