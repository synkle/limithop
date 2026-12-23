"""Supervisor: runs the tool and, when a hook asks for a switch, ends the session and continues in the next one."""
from __future__ import annotations

import os
import select
import shutil
import signal
import sys
import termios
import time
import tty

from .i18n import L
from .base import RUNS, ConfigError, context_of, notify, read_json, write_json
from .core import auto_next, mark_blocked, would_loosen, write_handoff
from .tools import tool_of

# Leave the alternate screen, mouse, paste and extended keyboard modes and show the cursor (Codex does not on SIGTERM).
RESET = "\033[?1049l\033[?1000l\033[?1002l\033[?1003l\033[?1004l\033[?1006l\033[?2004l\033[?2026l\033[<u\033[>4;0m\033[?25h\033[0m\r\n"
CONTINUE = L("Continue the work that was interrupted by a usage limit. Check the current state of the files first.")
CHECK = L("If there is work left, continue it. If not, just tell me where things stand.")
MAX_SWITCHES = 5  # More hops than this within 10 minutes stops automatic switching.
QUICK = 10  # If the new tool fails within this many seconds, go back to the original session.


def handoff_prompt(path, prompt: str) -> str:
    return L("Read %s to understand the work in progress. Check the current state of the files first.\n\n%s") % (path, prompt or L("Continue the interrupted work."))


def _terminate(pid: int) -> None:
    # Give exit hooks (saving records, etc.) time to finish.
    for sig, wait in ((signal.SIGTERM, 25), (signal.SIGKILL, 5)):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        end = time.time() + wait
        while time.time() < end:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return
            time.sleep(0.05)


def _countdown(sec: int) -> bool:
    """Enter hops now; n, Esc or Ctrl-C cancels; doing nothing hops."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        mode = termios.tcgetattr(fd)
        mode[3] &= ~termios.ISIG  # Read Ctrl-C as a key instead of a signal.
        termios.tcsetattr(fd, termios.TCSAFLUSH, mode)
        end = time.time() + sec
        while time.time() < end:
            print(L("\r  Hopping in %2ds. Enter: now · n: cancel ") % max(1, round(end - time.time())), end="", flush=True)
            if select.select([fd], [], [], 0.5)[0]:
                k = os.read(fd, 16)
                if not k:  # The terminal is gone.
                    raise SystemExit(129)
                if k[:1] in (b"n", b"N", b"\x1b", b"\x03") or k.startswith("ㅜ".encode()):
                    return False
                if k[:1] in (b"\r", b"\n"):
                    return True
        return True
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        print()


def _watch(cfg, d, run, child) -> tuple[int, dict | None]:
    """(exit code, None) when the tool ends, (0, request) when a switch is requested."""
    req, last = d / "request.json", 0.0
    while True:
        pid, status = os.waitpid(child, os.WNOHANG | os.WUNTRACED)
        if pid:
            if os.WIFSTOPPED(status):  # Ctrl-Z: stop together with the tool and wake up together on fg.
                os.kill(os.getpid(), signal.SIGSTOP)
                os.kill(child, signal.SIGCONT)
                continue
            return (os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)), None
        if req.exists():
            time.sleep(0.7)  # Let the tool finish writing the blocked prompt and its transcript.
            r = read_json(req)
            req.unlink()
            if r:
                return 0, r
        if time.time() - last > 3 and cfg["auto_switch"] and not run.get("declined"):
            last = time.time()
            r = _limit_seen(cfg, d, run)
            if r:
                return 0, r
        time.sleep(0.2)


def _limit_seen(cfg, d, run) -> dict | None:
    """Some tools do not call a hook on a limit; detect it from the transcript."""
    s = read_json(d / "session.json", {}) or {}
    tool = tool_of(cfg, run["account"])
    if s.get("launch") != run["launch"] or run.get("seen") == run["launch"] or not tool.limit_reached(s.get("transcript")):
        return None
    run["seen"] = run["launch"]
    info = tool.read(s["transcript"])
    mark_blocked(run["account"], info["model"], "")
    cwd = s.get("cwd") or run["cwd"]
    opt = None if would_loosen(run, s.get("mode", "")) else auto_next(
        cfg, context_of(cfg, run["cwd"]), run["account"], info["model"], run["used"], context_of(cfg, cwd))
    if not opt:
        notify(L("AI limit reached: ") + os.path.basename(run["cwd"]), L("Run limithop next in that folder."))
        return None
    return {"option": opt, "reason": L("%s hit its limit.") % run["account"], "prompt": "", "hit": True, "sid": s["sid"], "model": info["model"],
            "cwd": cwd, "transcript": s["transcript"]}


def run(cfg: dict, account: str, args=(), model=None, resume=None, prompt=None) -> int:
    tool, acc = tool_of(cfg, account), cfg["accounts"][account]
    tool.prepare(acc)
    args = list(args)
    if not (sys.stdin.isatty() and sys.stdout.isatty() and tool.interactive(args)):
        argv = tool.argv(acc, args, model, resume, prompt)
        os.execvpe(argv[0], argv, tool.env(acc))
    RUNS.mkdir(parents=True, exist_ok=True, mode=0o700)
    d = RUNS / ("%d-%d" % (os.getpid(), time.time()))
    d.mkdir(mode=0o700)
    kept = {account: tool.carry(args)}  # Per account: arguments to keep when relaunching.
    state = {"cwd": os.getcwd(), "used": {tool.name: account}, "launch": 0}
    if kept[account] is None and cfg["auto_switch"]:
        state["declined"] = True
        print(L("[limithop] An argument cannot be kept on relaunch, so automatic switching is off for this run."))
    switches: list[float] = []
    fd = sys.stdin.fileno()
    saved, child, back = termios.tcgetattr(fd), 0, None  # back: where to return if the next tool dies right away.

    def forward(sig, _):
        if not child:
            raise SystemExit(128 + sig)
        try:
            os.kill(child, sig)
        except ProcessLookupError:
            pass

    def launch() -> int:
        tool, acc = tool_of(cfg, account), cfg["accounts"][account]
        tool.prepare(acc)
        extra = args if resume is None and state["launch"] == 0 else (kept.get(account) or [])
        given = list(acc.get("args", [])) + list(extra)
        state.update(account=account, tool=tool.name, model=model, launch=state["launch"] + 1, bypass=any(x in given for x in tool.bypass))
        state["used"][tool.name] = account
        write_json(d / "run.json", state)
        more = [x for x in tool.supervised_args() if x not in given]
        argv = tool.argv(acc, more + list(extra), model, resume, prompt)
        pid = os.posix_spawnp(argv[0], argv, dict(tool.env(acc), LIMITHOP_RUN=str(d)),
                              setsigdef=[signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP])
        write_json(d / "child.json", {"launch": state["launch"], "pid": pid})
        return pid

    def go_back(why):
        """Return to the original session and send the pending prompt again."""
        nonlocal account, model, resume, prompt, back
        print(RESET + L("[limithop] %s Returning to the original session.") % why)
        (account, model, resume, prompt), back = back, None
        state["declined"] = True  # Do not try again in this run.
        if prompt:
            print(L("  Your pending prompt:\n\n%s\n") % prompt)

    old = {s: signal.signal(s, h) for s, h in ((signal.SIGINT, lambda *_: None), (signal.SIGQUIT, lambda *_: None),
                                              (signal.SIGTERM, forward), (signal.SIGHUP, forward))}
    try:
        while True:
            begun = time.time()
            try:
                child = launch()
            except (OSError, ConfigError) as e:
                if not back:
                    raise ConfigError(L("Could not start %s: %s") % (account, e))
                go_back(L("Could not start %s (%s).") % (account, e))
                continue
            code, req = _watch(cfg, d, state, child)
            if not req:
                child = 0
                termios.tcsetattr(fd, termios.TCSADRAIN, saved)
                if code > 128:
                    print(RESET, end="")
                if back and code not in (0, 129, 130, 143) and time.time() - begun < QUICK:
                    go_back(L("%s ended right away (code %d).") % (account, code))
                    continue
                return code
            opt = req["option"]
            why = tool_of(cfg, opt["account"]).ready(cfg["accounts"][opt["account"]])
            _terminate(child)
            child = 0
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            back = (account, req.get("model") if tool_of(cfg, account).name != "agy" else None, req["sid"],
                    None if req.get("asked") else req["prompt"] or None)  # A cancelled request from the chat should not run there.
            print(RESET + L("[limithop] %s\n  Next: %s (%d%% used)") % (req["reason"], opt["label"], opt["used"]))
            switches = [t for t in switches if t > time.time() - 600] + [time.time()]
            if why or len(switches) > MAX_SWITCHES:
                go_back(why or L("Too many switches within 10 minutes. Choose yourself with limithop next."))
                continue
            if opt["kind"] != "model" and kept.get(account):
                print(L("  Arguments given only to this run are not carried over to another tool: %s") % " ".join(kept[account]))
            notify(L("AI switched: ") + os.path.basename(req["cwd"]), "%s %s" % (req["reason"], opt["label"]))
            if not _countdown(cfg["countdown"]):
                go_back(L("Cancelled."))
                continue
            if opt["kind"] == "model":
                model, resume, prompt = opt["model"], req["sid"], req["prompt"] or CONTINUE
            else:
                try:
                    memo = write_handoff(cfg, tool_of(cfg, account), req["cwd"], req["sid"], req["transcript"], req["reason"], state["cwd"])
                except OSError as e:
                    go_back(L("Could not write the handoff memo (%s).") % e)
                    continue
                account, model, resume, prompt = opt["account"], opt["model"], None, handoff_prompt(memo, req["prompt"])
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        shutil.rmtree(d, ignore_errors=True)
