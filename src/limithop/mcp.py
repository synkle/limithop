"""MCP server over stdio: lets the agent read usage, find sessions, write memos and hop when the user asks.

It cannot change settings, and it only hops to stops the user already allowed. Another account of the same
service is never offered.
"""
from __future__ import annotations

import json
import os
import time

from . import __version__, core, hook
from .base import RUNS, ConfigError, context_of, load, read_json, real, write_json
from .tools import REGISTRY

VERSIONS = ("2025-11-25", "2025-06-18", "2024-11-05")
FOLDER = {"type": "string", "description": "Absolute path of the project folder. Default: the folder of this session."}
TOOLS = [
    {"name": "usage", "annotations": {"readOnlyHint": True},
     "description": "How much of the Claude Code, Codex and Antigravity usage limits is used, when they reset, and where this session can hop.",
     "inputSchema": {"type": "object", "properties": {"folder": FOLDER}}},
    {"name": "sessions", "annotations": {"readOnlyHint": True},
     "description": "Recent Claude Code, Codex and Antigravity sessions of a project folder, with the last request of each. Use it to find work to pick up.",
     "inputSchema": {"type": "object", "properties": {"folder": FOLDER}}},
    {"name": "handoff", "annotations": {"readOnlyHint": False, "destructiveHint": False},
     "description": "Write a local handoff memo for one session (recent requests, last answers, git state) and return it. "
                    "Use it when the user wants to continue work from another session here.",
     "inputSchema": {"type": "object", "properties": {"session": {"type": "string", "description": "Session id from the sessions tool."}, "folder": FOLDER},
                     "required": ["session"]}},
    {"name": "hop", "annotations": {"readOnlyHint": False, "destructiveHint": True},
     "description": "Continue this work with another model or coding agent. Call it only when the user asks to switch. This session ends after your "
                    "current answer and the user gets a countdown to cancel, so finish or stop background work first and end your turn right after calling it.",
     "inputSchema": {"type": "object", "properties": {
         "to": {"type": "string", "description": "A stop from the usage tool: \"model\" or an account name. Default: the first one with room."},
         "next": {"type": "string", "description": "What to do next, written as an instruction. It becomes the first prompt after the hop."}}}},
]


def _run():
    """The limithop run this server belongs to. Codex does not pass its environment on, so look at the parent processes."""
    table = hook._processes()
    for d in RUNS.glob("*"):
        run, child, ses = (read_json(d / n, {}) or {} for n in ("run.json", "child.json", "session.json"))
        if run and hook.alive(run) and child.get("launch") == ses.get("launch") == run.get("launch") and hook._direct(child["pid"], table=table):
            return d, run, ses
    return None


def _folder(cfg, args) -> str:
    """Keep contexts apart: from a work folder you cannot look at a personal one, and the other way round."""
    here = os.getcwd()
    folder = real(args.get("folder") or here)
    mine = context_of(cfg, here)
    if mine and context_of(cfg, folder) != mine:
        raise ConfigError("%s is outside the context of this session (%s)." % (folder, cfg["contexts"][mine]["label"]))
    return folder


def _stops(cfg, found) -> tuple[str, list[dict]]:
    """(reason why hopping is impossible, stops with room)"""
    if not found:
        return ("limithop cannot hop from this session: it was not started through limithop, or cannot be matched to its run "
                "(a session in a shared server, for example). The user can run `limithop next` in this folder instead."), []
    _, run, ses = found
    if run.get("declined"):
        return "Hopping is off for this run: the user cancelled a hop, a hop failed, an argument cannot be kept, the session uses a shared server, or the config changed during the session.", []
    if core.would_loosen(run, ses.get("mode", "")):
        return "This session has tighter permissions than it started with, and a relaunch would lose them.", []
    st = read_json(core.session_file(run["tool"], ses["sid"]), {}) or {}
    model = REGISTRY[run["tool"]].read(ses.get("transcript", ""))["model"] or st.get("start_model") or run.get("model") or ""
    stops = list(core.stops(cfg, context_of(cfg, run["cwd"]), run["account"], model, run["used"], context_of(cfg, ses.get("cwd") or run["cwd"]), 98))
    return ("" if stops else "No allowed stop has room. The user allows stops with `limithop config set auto.<context>.<account> on`."), stops


def _to(stop) -> str:
    return "model" if stop["kind"] == "model" else stop["account"]


def usage(cfg, args):
    ctx = context_of(cfg, _folder(cfg, args))
    cache = core.refresh(cfg, 300)
    names = list(cfg["accounts"])
    if ctx:
        c = cfg["contexts"][ctx]
        names = [n for n in names if n in c["accounts"] or n in c["auto"]]
    accounts = []
    for n in names:
        u = core.usage(n, cache)
        accounts.append({"account": n, "tool": cfg["accounts"][n]["tool"],
                         "limits": [{"name": r["name"], "used_percent": r["used"], "resets": r["resets"]} for r in u["limits"]] if u else [],
                         "lookup_failed": u is None or u["failed"]})
    found = _run()
    why, stops = _stops(cfg, found)
    return {"context": cfg["contexts"][ctx]["label"] if ctx else None, "this_account": found[1]["account"] if found else None, "accounts": accounts,
            "hop": {"possible": not why, "reason": why, "stops": [{"to": _to(s), "label": s["label"], "used_percent": s["used"]} for s in stops]}}


def sessions(cfg, args):
    folder = _folder(cfg, args)
    return {"folder": folder, "sessions": [{"session": s["sid"], "tool": s["tool"], "last_request": s["last"], "stopped_by_limit": s["blocked"],
                                            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(s["at"]))} for s in core.sessions_for(cfg, folder)]}


def handoff(cfg, args):
    folder = _folder(cfg, args)
    s = next((s for s in core.sessions_for(cfg, folder) if s["sid"] == args.get("session")), None)
    if not s:
        raise ConfigError("No such session in %s. Call the sessions tool first." % folder)
    path = core.write_handoff(cfg, REGISTRY[s["tool"]], folder, s["sid"], s["transcript"], "mcp")
    return {"path": str(path), "memo": path.read_text(encoding="utf-8")}


def hop(cfg, args):
    core.refresh(cfg, 300)
    found = _run()
    why, stops = _stops(cfg, found)
    if why:
        raise ConfigError(why)
    to = args.get("to")
    stop = next((s for s in stops if to in (None, "", _to(s))), None)
    if not stop:
        raise ConfigError("Cannot hop to %s. Allowed stops with room: %s" % (to, ", ".join(map(_to, stops))))
    d, run, _ = found
    write_json(d / "asked.json", {"launch": run["launch"], "option": stop, "prompt": core.mask(str(args.get("next") or ""))})  # Written by the agent, not the user.
    return {"next": stop["label"], "note": "The hop starts when your answer ends. End your turn now."}


CALLS = {"usage": usage, "sessions": sessions, "handoff": handoff, "hop": hop}


def answer(msg: dict) -> dict | None:
    """Reply to one JSON-RPC message. None for notifications."""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None or not method:
        return None

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def error(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in VERSIONS else VERSIONS[0], "capabilities": {"tools": {}},
                   "serverInfo": {"name": "limithop", "version": __version__}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method != "tools/call":
        return error(-32601, "Unknown method: %s" % method)
    if params.get("name") not in CALLS:
        return error(-32602, "Unknown tool: %s" % params.get("name"))
    try:
        text, bad = json.dumps(CALLS[params["name"]](load(), params.get("arguments") or {}), ensure_ascii=False), False
    except Exception as e:  # The agent reads the reason. The server must keep running.
        text, bad = str(e) if isinstance(e, ConfigError) else "%s: %s" % (type(e).__name__, e), True
    return ok({"content": [{"type": "text", "text": text}], "isError": bad})


def serve() -> int:
    # Keep the protocol streams to ourselves, so that nothing we call can read from or print into them.
    src, dst = os.fdopen(os.dup(0), "r", encoding="utf-8"), os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(2, 1)
    for line in src:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
            out = answer(msg) if isinstance(msg, dict) else {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        except ValueError:
            out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if out:
            dst.write(json.dumps(out, ensure_ascii=False) + "\n")
            dst.flush()
    return 0
