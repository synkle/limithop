"""Supervisor: runs the tool and, when a hook asks for a switch, ends the session and continues in the next one."""
from __future__ import annotations

import errno
import os
import select
import shutil
import signal
import sys
import termios
import time
import tty

from .i18n import L
from .base import RUNS, ConfigError, context_of, load, notify, read_json, write_json
from .core import ident, mark_blocked, stops, target, would_loosen, write_handoff
from .tools import REGISTRY, tool_of

# Leave the alternate screen, mouse, paste and extended keyboard modes and show the cursor (Codex does not on SIGTERM).
RESET = "\033[?1049l\033[?1000l\033[?1002l\033[?1003l\033[?1004l\033[?1006l\033[?2004l\033[?2026l\033[<u\033[>4;0m\033[?25h\033[0m\r\n"
CONTINUE = L("Continue the work that was interrupted by a usage limit. Check the current state of the files first.")
CHECK = L("If there is work left, continue it. If not, just tell me where things stand.")
MAX_SWITCHES = 5  # More hops than this within 10 minutes stops automatic switching.
QUICK = 10  # If the new tool fails within this many seconds, go back to the original session.
RECENT = 30  # Seconds a signal to end still counts when a hop request comes in after it.


def handoff_prompt(path, prompt: str) -> str:
    return L("Read %s to understand the work in progress. Check the current state of the files first.\n\n%s") % (path, prompt or L("Continue the interrupted work."))


def _say(text: str) -> None:
    """A message must never get in the way of a hop, whatever the terminal can show."""
    enc = sys.stdout.encoding or "utf-8"
    try:
        print(text.encode(enc, "backslashreplace").decode(enc), flush=True)
    except (OSError, ValueError, LookupError):
        pass


def _record(path, data) -> None:
    """Records only let the hooks find this run. Failing to save one must not stop the tool."""
    try:
        write_json(path, data)
    except OSError:
        pass


def _reload(cfg: dict, run: dict) -> None:
    """The hooks read the config fresh, so follow it. A broken edit keeps the old one. Accounts this run has used keep
    the definition they were started with, so a session never comes back on another login."""
    try:
        new = load()
    except Exception:
        return
    mine = {run["account"], *run.get("used", {}).values()}
    new["accounts"].update({n: a for n, a in cfg["accounts"].items() if n in mine})
    cfg.clear()
    cfg.update(new)


def _usable(cfg: dict, run: dict, r: dict) -> bool:
    """The hook chose from a config it read itself. Check the choice against what this run knows."""
    opt = r["option"]
    name = opt["account"]
    if opt["kind"] == "model":
        return name == run["account"]
    if name not in cfg["accounts"] or tool_of(cfg, name).name == run["tool"] or r.get("target") not in (None, ident(cfg, name)):
        return False
    ctx, also = context_of(cfg, run["cwd"]), context_of(cfg, r["cwd"])
    return bool(ctx) and any(target(cfg, ctx, also, run["used"], x) == name for x in cfg["contexts"][ctx]["auto"] if x != "model")


def _restore(fd: int, saved) -> None:
    try:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    except (termios.error, OSError):
        raise SystemExit(129)  # The terminal is gone: nothing to come back to.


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
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            print()
        except (termios.error, OSError):
            pass  # The terminal is gone. Keep the exit that is already under way.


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
        try:  # The tool is running: whatever goes wrong here means no hop, never the end of the supervisor.
            if req.exists():
                time.sleep(0.7)  # Let the tool finish writing the blocked prompt and its transcript.
                r = read_json(req)
                req.unlink()
                # A late hook of a session that was already ended can leave a request behind. Older hooks send no launch.
                if r and r.get("launch", run["launch"]) == run["launch"]:
                    _reload(cfg, run)
                    if _usable(cfg, run, r):
                        return 0, r
                    # Stop hopping in this run, or the hook would block and request again on every prompt.
                    run["declined"] = True
                    _record(d / "run.json", run)
                    # Nothing may be printed over the running tool, so keep a blocked prompt until it ends.
                    kept = r["prompt"] and not r.get("asked")
                    if kept:
                        run.setdefault("unsent", []).append(r["prompt"])
                    notify(L("limithop did not hop to %s") % r["option"]["account"],
                           L("The config changed, so hopping is off until you restart this session. Type your prompt again; it is also shown when this session ends.") if kept
                           else L("The config changed, so hopping is off until you restart this session."))
            if time.time() - last > 3 and not run.get("declined"):  # Also with hopping off: the memo is still wanted.
                last = time.time()
                r = _limit_seen(cfg, d, run)
                if r:
                    return 0, r
        except Exception:
            pass
        time.sleep(0.2)


def _limit_seen(cfg, d, run) -> dict | None:
    """Some tools do not call a hook on a limit; detect it from the transcript."""
    s = read_json(d / "session.json", {}) or {}
    tool = tool_of(cfg, run["account"])
    if s.get("launch") != run["launch"] or run.get("seen") == run["launch"] or not tool.limit_reached(s.get("transcript")):
        return None
    run["seen"] = run["launch"]
    _reload(cfg, run)
    info = tool.read(s["transcript"])
    mark_blocked(run["account"], info["model"], "")
    cwd = s.get("cwd") or run["cwd"]
    found = [] if not cfg["auto_switch"] or would_loosen(run, s.get("mode", "")) else list(stops(
        cfg, context_of(cfg, run["cwd"]), run["account"], info["model"], run["used"], context_of(cfg, cwd)))
    opt, saved = found[0] if found else None, False
    if not opt or opt["kind"] != "model":
        try:  # No request from a hook here, so make sure the memo can be written before the session is ended.
            write_handoff(cfg, tool, cwd, s["sid"], s["transcript"], L("limit reached"), run["cwd"])
            saved = True
        except (OSError, ValueError):
            opt = next((o for o in found if o["kind"] == "model"), None)  # Needs no memo.
    if not opt:
        notify(L("AI limit reached: ") + os.path.basename(run["cwd"]),
               L("Handoff memo saved. Run limithop next in that folder.") if saved else L("Run limithop next in that folder."))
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
    d = RUNS / ("%d-%d" % (os.getpid(), time.time()))
    try:
        RUNS.mkdir(parents=True, exist_ok=True, mode=0o700)
        d.mkdir(mode=0o700)
    except OSError as e:
        _say(L("[limithop] Could not create the run folder (%s). Starting without automatic switching.") % e)
        argv = tool.argv(acc, args, model, resume, prompt)
        os.execvpe(argv[0], argv, tool.env(acc))
    kept = {account: tool.carry(args)}  # Per account: arguments to keep when relaunching.
    homes = {t.home_env: os.environ[t.home_env] for t in REGISTRY.values() if t.home_env in os.environ}
    state = {"pid": os.getpid(), "cwd": os.getcwd(), "used": {tool.name: account}, "launch": 0, "homes": homes}
    server = tool.wants_server([*acc.get("args", []), *args])
    unfollowed = L("[limithop] With %s, limithop cannot follow this session, so automatic switching is off for this run.")
    cannot_hop = bool(server) or kept[account] is None  # From the start: then the shared server is left alone.
    if cannot_hop:
        state["declined"] = True  # Even while switching is off: it can be turned on during the run.
        if cfg["auto_switch"]:
            print(unfollowed % server if server else L("[limithop] An argument cannot be kept on relaunch, so automatic switching is off for this run."))
    switches: list[float] = []
    fd = sys.stdin.fileno()
    saved, child, back = termios.tcgetattr(fd), 0, None  # back: where to return if the next tool dies right away.
    got: list = []  # (time, signal) of each signal that asked this run to end.

    def forward(sig, _):
        got.append((time.time(), sig))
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
        own = tool.wants_server(given)
        if own and not cannot_hop:  # Hopped into an account that uses the shared server.
            state["declined"] = True
            _say(unfollowed % own)
        _record(d / "run.json", state)
        names = [tool.flag_name(x) for x in given]
        more = [] if own or cannot_hop else [x for x in tool.supervised_args() if x not in names]
        for stale in ("request.json", "asked.json"):  # Left by a late hook of the session before.
            try:
                (d / stale).unlink()
            except OSError:
                pass
        argv = tool.argv(acc, more + list(extra), model, resume, prompt)
        pid = os.posix_spawnp(argv[0], argv, dict(tool.env(acc), LIMITHOP_RUN=str(d)),
                              setsigdef=[signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP])
        _record(d / "child.json", {"launch": state["launch"], "pid": pid})
        return pid

    def go_back(why):
        """Return to the original session and send the pending prompt again."""
        nonlocal account, model, resume, prompt, back
        _say(RESET + L("[limithop] %s Returning to the original session.") % why)
        (account, model, resume, prompt), back = back, None
        state["declined"] = True  # Do not try again in this run.
        if prompt:
            _say(L("  Your pending prompt:\n\n%s\n") % prompt)

    old = {s: signal.signal(s, h) for s, h in ((signal.SIGINT, lambda *_: None), (signal.SIGQUIT, lambda *_: None),
                                              (signal.SIGTERM, forward), (signal.SIGHUP, forward))}
    try:
        while True:
            try:
                child = launch()
            except Exception as e:  # Also ValueError for a NUL byte in an argument, for example.
                if not back:
                    raise ConfigError(L("Could not start %s: %s") % (account, e))
                go_back(L("Could not start %s (%s).") % (account, e))
                continue
            begun = time.time()  # Not before launch(): it can take long (a login, codex --help).
            code, req = _watch(cfg, d, state, child)
            if not req:
                child = 0
                _restore(fd, saved)
                if code > 128:
                    print(RESET, end="")
                if back and not got and code not in (0, 129, 130, 143) and time.time() - begun < QUICK:
                    go_back(L("%s ended right away (code %d).") % (account, code))
                    continue
                return code
            opt = req["option"]
            # A signal the tool lived through long ago does not count. One just before the request, or from here on, does.
            got[:] = [x for x in got if x[0] > time.time() - RECENT]
            try:
                why = tool_of(cfg, opt["account"]).ready(cfg["accounts"][opt["account"]])
            except Exception as e:
                why = L("Could not hop (%s).") % e
            back = (account, req.get("model") if tool_of(cfg, account).name != "agy" else None, req["sid"],
                    None if req.get("asked") else req["prompt"] or None)  # A cancelled request from the chat should not run there.
            _terminate(child)
            child = 0
            if got:  # Told to end while the session was closing: do not start anything again.
                _restore(fd, saved)  # Exits here if the terminal is gone.
                _say(RESET)
                if req["prompt"]:
                    _say(L("  Your pending prompt:\n\n%s\n") % req["prompt"])
                return 128 + got[0][1]
            try:  # The session is gone now: whatever fails from here on has to bring it back, with the prompt.
                _restore(fd, saved)
                _say(RESET + L("[limithop] %s\n  Next: %s (%d%% used)") % (req["reason"], opt["label"], opt["used"]))
                switches = [t for t in switches if t > time.time() - 600] + [time.time()]
                if why or len(switches) > MAX_SWITCHES:
                    go_back(why or L("Too many switches within 10 minutes. Choose yourself with limithop next."))
                    continue
                if opt["kind"] != "model" and kept.get(account):
                    _say(L("  Arguments given only to this run are not carried over to another tool: %s") % " ".join(kept[account]))
                notify(L("AI switched: ") + os.path.basename(req["cwd"]), "%s %s" % (req["reason"], opt["label"]))
                if not _countdown(cfg["countdown"]):
                    go_back(L("Cancelled."))
                    continue
                if opt["kind"] == "model":
                    model, resume, prompt = opt["model"], req["sid"], req["prompt"] or CONTINUE
                else:
                    try:
                        memo = write_handoff(cfg, tool_of(cfg, account), req["cwd"], req["sid"], req["transcript"], req["reason"], state["cwd"])
                    except (OSError, ValueError) as e:
                        go_back(L("Could not write the handoff memo (%s).") % e)
                        continue
                    account, model, resume, prompt = opt["account"], opt["model"], None, handoff_prompt(memo, req["prompt"])
            except Exception as e:
                if isinstance(e, termios.error) or getattr(e, "errno", None) == errno.EIO:
                    raise SystemExit(129)
                go_back(L("Could not hop (%s).") % e)
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        shutil.rmtree(d, ignore_errors=True)
        for p in state.get("unsent", []):
            _say(L("  Your pending prompt:\n\n%s\n") % p)
