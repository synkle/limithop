"""Command line entry point."""
from __future__ import annotations

import argparse
import base64
import functools
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, core, install, launch, settings, shellrc
from .boot import private_cache
from .i18n import L, language
from .base import CACHE, CONFIG, MENUBAR, RUNS, STATE_DIR, TOOLS, ConfigError, check_account, context_of, load, notify, read_json, validate, write_json
from .tools import REGISTRY, binary, tool_of


def _ask(q: str, default: str = "") -> str:
    try:
        return input("%s%s: " % (q, " [%s]" % default if default else "")).strip() or default
    except EOFError:
        return default


YES = ("y", "yes", "ㅛ", "예", "네")


def _yes(q: str) -> bool:
    """Only a clear yes counts. No input at all raises EOFError: nothing may be changed then."""
    return input(q + ": ").strip().lower() in YES


def _pick(q: str, n: int) -> int | None:
    s = _ask(q)
    return int(s) - 1 if s.isdigit() and 1 <= int(s) <= n else None


# ---------- setup ----------

def _ask_folders() -> list[str]:
    print(L("Folders that are not listed never send work to another tool on their own."))
    home = os.path.realpath(Path.home())
    while True:
        paths = []
        for p in filter(None, (x.strip() for x in input(L("In which folders? (for example ~/code, ~/work; Enter for none)") + ": ").split(","))):
            full = os.path.abspath(os.path.expanduser(p))
            if not os.path.isdir(full):
                print(L("No such folder: %s") % p)
                break
            covers = os.path.realpath(full).rstrip("/") + "/"
            if (home + "/").startswith(covers) and not _yes(L("%s covers everything in your home folder. Allow it for all of that? (y/N)") % p):
                break
            here = os.path.abspath(Path.home())
            paths.append("~" + full[len(here):] if full == here or full.startswith(here + "/") else full)
        else:
            return paths


def _ask_takeover(accounts: dict) -> list[str]:
    """Which accounts may take over, in the order named. Only names, "all" or nothing count, and nothing is picked for
    the user among several accounts of one tool."""
    names = sorted(accounts, key=lambda n: TOOLS.index(accounts[n]["tool"]))
    lower = {n.lower(): n for n in reversed(names)}
    question = L("When a limit is near, limithop can continue your work in another tool. Which may take over, in the order to try? %s.\n"
                 "The company gets your request and a summary of the session, and its tool can read the full transcript. "
                 "(names, all, Enter for none)") % ", ".join("%s (%s)" % (n, settings.COMPANY[accounts[n]["tool"]]) for n in names)
    while True:
        typed = input(question + ": ").replace(",", " ").split()
        if [x.lower() for x in typed] in (["n"], ["no"], ["none"]):
            return []
        chosen = names if [x.lower() for x in typed] == ["all"] else list(dict.fromkeys(x if x in accounts else lower.get(x.lower(), x) for x in typed))
        unknown = [n for n in chosen if n not in accounts]
        tools = [accounts[n]["tool"] for n in chosen if n in accounts]
        same = [n for n in chosen if n in accounts and tools.count(accounts[n]["tool"]) > 1]
        if unknown:
            print(L("Not one of these names: %s. Type names from the list, all, or just Enter.") % ", ".join(unknown))
        elif same:
            print(L("%s are accounts of one service, and limithop never switches between those by itself. Name one account per tool.") % ", ".join(same))
        else:
            return chosen


def _ask_contexts(accounts: dict) -> dict:
    """Ask where another tool may continue the work. Empty unless a tool and a folder were both given."""
    allowed = _ask_takeover(accounts) if len({x["tool"] for x in accounts.values()}) > 1 else []
    paths = _ask_folders() if allowed else []
    return {"projects": {"label": L("Projects"), "paths": paths, "accounts": list(accounts), "auto": ["model", *allowed]}} if paths else {}


def _new_config(a) -> dict | None:
    """The settings of a first setup. Not written yet."""
    found = [t for t in TOOLS if binary(t)]
    if not found:
        print(L("None of claude, codex or agy is installed."))
        return None
    accounts = {t: {"tool": t} for t in found}
    for t in found:  # Keep a custom config folder the user already works with.
        if REGISTRY[t].home_env and os.environ.get(REGISTRY[t].home_env):
            accounts[t]["dir"] = REGISTRY[t].home({})
    contexts = {}
    if not a.yes:
        print(L("Found: %s\nYour existing logins on this computer are used as they are.\n") % ", ".join(found))
        contexts = _ask_contexts(accounts)
    return {"accounts": accounts, "contexts": contexts, "warn": 80, "switch": 90, "auto_switch": True, "countdown": 10,
            "fallback_model": {"claude": "opus"}, "lang": language()}


def _confirm(new_settings: bool, hooks, shell) -> str:
    """List every file that will change and ask once: "all", "hooks" or ""."""
    print(L("\nThese files will be changed. What is in them stays, and originals are backed up."))
    if new_settings:
        print(L("  %s  (limithop settings)") % CONFIG)
    for p in hooks:
        print(L("  %s  (limithop hooks)") % p)
    for p in shell["edits"] if shell else ():
        real = os.path.realpath(p)
        name = "%s -> %s" % (p, real) if real != str(p) else str(p)
        print({"add": L("  %s  (adds this line)"), "replace": L("  %s  (replaces the old limithop line with this one)"),
               "remove": L("  %s  (turns off an old limithop line)")}[shell["verb"]] % name)
        if shell["verb"] != "remove":
            print("      " + shell["line"])
    both = hooks and shell and shell["edits"]
    answer = input(L("Change them? (Y/n, h: hooks only) ") if both else L("Change them? (Y/n) ")).strip().lower()
    return "all" if answer in ("", *YES) else "hooks" if both and answer in ("h", "ㅗ") else ""


def _fish(cfg) -> None:
    run = " ".join(map(shlex.quote, shellrc.words()))
    print(L("limithop cannot set up fish. To use the account names as commands, add to ~/.config/fish/config.fish:"))
    for n in cfg["accounts"]:
        if _usable_name(n):
            print("  function %s; %s run %s -- $argv; end" % (n, run, n))


def _usable_name(name: str) -> bool:
    """Whether an account can be a shell command of its own name."""
    return not (name in shellrc.WORDS or name.startswith("-") or name == "limithop")


def _name_notes(cfg) -> list[str]:
    return [L("No shell command for the account %s: the shell uses that name itself. Start it with: limithop run %s") % (n, n)
            for n in cfg["accounts"] if n != "limithop" and not _usable_name(n)]


def _next_steps(cfg, shell, in_place: bool, agent: bool) -> None:
    """The line is called ready only if it is there."""
    name = next(iter(cfg["accounts"]))
    run = name if _usable_name(name) else "limithop run " + name
    print()
    for note in _name_notes(cfg):
        print(note)
    if in_place:
        print(L("Next: open a new terminal and run %s") % run)
    elif shell and shell["state"] == "other" and not shell["why"]:
        print(L("Your shell file has its own limithop line, so it was left alone: %s") % " | ".join(shell["other"]))
        print(L("Next: if that line works, open a new terminal and run %s") % run)
    else:
        if shellrc.shell() == "fish":
            _fish(cfg)
        else:
            if shell and shell["why"]:
                print(L("limithop did not change your shell file (%s): %s.") % (shell["file"], shell["why"]))
                print(L("To do it yourself, add this line:"))
            elif shell and shell["state"] == "old":  # Adding another line would load the old form as well.
                print(L("Your shell file (%s) has an older limithop line. Replace it with:") % shell["file"])
            else:
                print(L("To use the account names as commands, add this line to your shell file (%s):") % (shell["file"] if shell else "~/.zshrc, ~/.bashrc"))
            print("  " + (shell["line"] if shell else shellrc.line()))
            if agent and not (shell and shell["why"]):
                print(L("Or, after asking the user: limithop init --yes --shell"))
        print(L("Next: after adding the line above, open a new terminal and run %s") % run)
    if any(x["tool"] == "codex" for x in cfg["accounts"].values()) and install.codex_hooks(cfg) != "ran":
        print(L("In codex, type /hooks and trust the limithop hooks. Codex skips them until you do."))


def cmd_init(a) -> int:
    try:  # Nothing is written until every question has an answer.
        return _setup(a)
    except EOFError:
        print()
        print(L("No answer, so nothing was changed. Run limithop init in a terminal, or limithop init --yes."))
        return 1


def _setup(a) -> int:
    new, raw = not CONFIG.exists(), None
    if new:
        raw = _new_config(a)
        if raw is None:
            return 1
    else:
        print(L("Config already exists: %s") % CONFIG)
        # Without a context no other tool can be turned on, so ask again.
        if not a.yes and os.name != "nt" and not load()["contexts"]:
            contexts = _ask_contexts(load()["accounts"])
            if contexts:
                raw = dict(read_json(CONFIG), contexts=contexts)
    cfg = validate(json.loads(json.dumps(raw))) if raw else load()

    def save():
        if raw:
            write_json(CONFIG, raw, 0o600 if new else None)
    if os.name == "nt":
        save()
        print(L("On Windows only the usage display and settings work. No hooks were added."))
        return 0
    shell, hooks = shellrc.plan(), install.pending(cfg)
    edit = bool(shell and shell["edits"]) and (not a.yes or a.shell)
    choice = "all"
    if not a.yes and (raw or hooks or edit):
        choice = _confirm(raw is not None, hooks, shell if edit else None)
        if not choice:
            print(L("Nothing was changed. Run limithop init again when you are ready."))
            return 0
    save()
    print("\n".join(install.apply(cfg, True)))
    in_place = bool(shell) and shell["state"] == "current" and not shell["why"]
    if edit and choice == "all":
        shell, done, in_place = shellrc.update()  # Reads again: the file may have changed while we asked.
        for text in done:
            print(text)
    _next_steps(cfg, shell, in_place, a.yes)
    return 0


def cmd_uninstall(a) -> int:
    try:
        cfg = load()
    except ConfigError:
        cfg = {"accounts": {}}
    print("\n".join(install.apply(cfg, False) + install.mcp(cfg, False)))
    link = os.path.expanduser("~/.local/bin/limithop")
    if os.path.islink(link) and os.path.realpath(link) == os.path.realpath(os.path.join(os.path.dirname(__file__), "../../bin/limithop")):
        # only the link made by install.sh; uv and pipx manage their own
        os.unlink(link)
        print(L("Removed command link: %s") % link)
    done, left = shellrc.remove()
    for text in done:
        print(text)
    cache = private_cache(os.environ.get("HOME"), create=False)
    if cache:  # Compiled modules are no record. Stop writing first, or a later import would bring the folder back.
        sys.dont_write_bytecode = True
        shutil.rmtree(cache, ignore_errors=True)
    if (STATE_DIR / "backup").is_dir():
        print(L("Backups of changed files are in %s") % (STATE_DIR / "backup"))
    if left:
        print(L("Remove the limithop line from your shell config to finish."))
    print(L("Config and records were kept: %s") % CONFIG.parent)
    return 0


def cmd_shell(a) -> int:
    """Turn account names into commands, dropping any alias of the same name."""
    start = install.invocation()
    found = shutil.which("limithop")
    # "command limithop" only while that finds this checkout. A package goes around its console script, which follows
    # PYTHONPATH, and a full path works without ~/.local/bin on PATH.
    by_name = len(start) == 1 and bool(found) and os.path.realpath(found) == os.path.realpath(start[0])
    run = "command limithop" if by_name else " ".join(map(shlex.quote, start))

    accounts = load()["accounts"]
    print("export LIMITHOP_SHELL=$$")  # For doctor: which shell has read the line. Its children inherit it, so it compares.

    def define(name, body):
        print("unalias %s 2>/dev/null; eval %s" % (name, shlex.quote('%s() { %s "$@"; }' % (name, body))))
    if not by_name:
        define("limithop", run)
    for n in accounts:
        if n == "limithop":  # It would replace the limithop command.
            print(L("[limithop] No shell command for the account limithop, the name is taken. Use: limithop run limithop"), file=sys.stderr)
        elif _usable_name(n):  # init and doctor say which names are left out.
            define(n, "%s run %s --" % (run, n))
    return 0


# ---------- usage ----------

def cmd_status(a) -> int:
    cfg = load()
    cache = core.refresh(cfg, 300) if not a.cached else read_json(CACHE, {}) or {}
    ctx = context_of(cfg, a.cwd or os.getcwd())
    if a.json:
        labels = {n: [c["label"] for c in cfg["contexts"].values() if n in c["accounts"]] for n in cfg["accounts"]}
        print(json.dumps({"settings": settings.view(cfg), "last_account": settings.last_account(cfg), "context": ctx, "context_accounts": cfg["contexts"][ctx]["accounts"] if ctx else [],
                          "accounts": [dict({"failed": bool((cache.get(n) or {}).get("failed"))}, name=n, tool=x["tool"], contexts=labels[n],
                                            **(core.usage(n, cache) or {})) for n, x in cfg["accounts"].items()]}, ensure_ascii=False))
        return 0
    if ctx:
        print(L("This folder: %s") % cfg["contexts"][ctx]["label"])
    for n, x in cfg["accounts"].items():
        u = core.usage(n, cache)
        mark = "*" if ctx and n in cfg["contexts"][ctx]["accounts"] else " "
        rows = "  ".join("%s %d%%" % (r["name"], r["used"]) for r in u["limits"]) if u else L("no data (check login)")
        print("%s %-10s %-7s %s" % (mark, n, x["tool"], rows))
    return 0


def cmd_refresh(a) -> int:
    core.refresh(load(), a.if_older)
    return 0


def cmd_menubar(a) -> int:
    """Output for SwiftBar and xbar."""
    cfg = load()
    cache = core.refresh(cfg, 30)

    def ansi(p):
        return "\033[%dm%d\033[0m" % (31 if p >= cfg["switch"] else 33 if p >= cfg["warn"] - 10 else 32, p)
    title = []
    for n, x in cfg["accounts"].items():
        u = core.usage(n, cache)
        title.append({"codex": "x", "agy": "g"}.get(x["tool"], "") + (ansi(u["main"]) if u and u["main"] is not None else "-"))
    show, icon = cfg["menubar"], ""
    if show != "numbers":  # A template image follows the light or dark menu bar.
        png = (Path(__file__).parent / "icon.png").read_bytes()
        icon = " templateImage=%s width=18 height=18" % base64.b64encode(png).decode()
    print(("" if show == "logo" else " ".join(title)) + " | ansi=true font=Menlo size=11%s\n---" % icon)
    exe, *pre = install.invocation()
    apps = launch.available(cfg) if sys.platform == "darwin" else []
    folders = launch.recent(cfg) if apps else {}
    for n, x in cfg["accounts"].items():
        e = cache.get(n) or {}
        print("%s   %s | size=13 refresh=true" % (n, _plain((x.get("email") or x["tool"]).split("@")[0])))
        for r in (core.usage(n, cache) or {}).get("limits", []):
            p, k = r["used"], min(20, round(r["used"] / 5))
            col = "#ff453a" if p >= cfg["switch"] else "#ff9f0a" if p >= cfg["warn"] - 10 else "#30d158"
            print("%-11s %s%s %3d%%  %s | font=Menlo size=12 trim=false color=%s refresh=true" % (
                _plain(r["name"]), "█" * k, "░" * (20 - k), p, "~ " + _plain(r["resets"]) if r["resets"] else "", col))
        if e.get("failed") or not e.get("rows"):
            print(L("Lookup failed: check login | size=12 color=#ff9f0a refresh=true"))
        if apps:
            print(L("Open a new session"))
            for text, folder in [(launch.short(f), f) for f in folders[n]] + [(L("Home folder"), str(Path.home()))]:
                _item(exe, 1, text, "open", n, "--cwd", folder, pre=pre, extra="terminal=false")
        print("---")
    print(L("Updated %s · Refresh now | refresh=true") % time.strftime("%H:%M"))
    _menubar_settings(cfg, functools.partial(_item, exe, pre=pre), apps)
    return 0


def _plain(text) -> str:
    """Text for a menu line: "|" starts its parameters and a line break starts another line."""
    return "".join(" " if launch.control(c) else c for c in str(text).replace("|", "/"))


def _item(exe, depth, text, *args, pre=(), checked=False, extra="terminal=false refresh=true") -> None:
    args = [str(x) for x in (*pre, *args)]
    if any(c == '"' or launch.control(c) for x in args for c in x):
        return  # A value that cannot be quoted could add parameters such as bash=, so leave the item out.
    text = _plain(text)
    params = " ".join('param%d="%s"' % (i, x) for i, x in enumerate(args, 1))
    print("%s%s | bash=\"%s\" %s %s%s" % ("--" * depth, text, exe, params, extra, " checked=true" if checked else ""))


def _menubar_settings(cfg, item, apps) -> None:
    def toggle(depth, text, key, on):
        item(depth, text, "config", "set", key, "off" if on else "on", checked=on)
    print("---")
    toggle(0, L("Automatic switching"), "auto_switch", cfg["auto_switch"])
    for key, text, values in (("warn", L("Warn at"), (60, 70, 80, 85, 90)), ("switch", L("Switch at"), (70, 80, 85, 90, 95))):
        print("%s %d%%" % (text, cfg[key]))
        for v in sorted({*values, cfg[key]}):
            item(1, "%d%%" % v, "config", "set", key, v, checked=v == cfg[key])
    print(L("Menu bar shows"))
    for v, text in zip(MENUBAR, (L("Numbers"), L("Logo"), L("Logo and numbers"))):
        item(1, text, "config", "set", "menubar", v, checked=v == cfg["menubar"])
    if apps:
        print(L("Open sessions in"))
        for v in apps:
            item(1, {"iterm": "iTerm2", "herdr": "Herdr", "terminal": "Terminal"}.get(v, v), "config", "set", "launcher", v,
                 checked=v == launch.default(cfg))
    for c in settings.view(cfg)["contexts"]:
        print(L("%s: where to hop automatically") % _plain(c["label"]))
        for x in c["choices"]:
            toggle(1, x["label"], "auto.%s.%s" % (c["name"], x["id"]), x["id"] in c["auto"])
    print(L("Open config file | bash=/usr/bin/open param1=-t param2=\"%s\" terminal=false") % CONFIG)
    item(0, L("Check installation"), "doctor", extra="terminal=true")


def cmd_config(a) -> int:
    if a.action == "set":
        if not a.key or a.value is None:
            raise ConfigError(L("limithop config set <key> <value>"))
        settings.change(a.key, a.value)
    print(json.dumps(settings.view(load()), ensure_ascii=False, indent=None if a.action == "set" else 2))
    return 0


# ---------- running ----------

def cmd_run(a) -> int:
    if os.name == "nt":
        raise ConfigError(L("Automatic switching does not work on Windows yet. Run it inside WSL."))
    from .run import run
    try:
        cfg = load()
    except Exception as e:
        return _run_unsupervised(a, e)
    if a.account not in cfg["accounts"]:
        raise ConfigError(L("Unknown account: %s (available: %s)") % (a.account, ", ".join(cfg["accounts"])))
    return run(cfg, a.account, a.args)


def _run_unsupervised(a, why) -> int:
    """`limithop run` stands in for the user's command, so a broken config must not take the tool away.
    Only with an account entry that is sound as written: never start with another login than the configured one."""
    raw = read_json(CONFIG)
    accounts = raw.get("accounts") if isinstance(raw, dict) else None
    acc = accounts.get(a.account) if isinstance(accounts, dict) else None
    try:
        check_account(a.account, acc)
        sound = True
    except ConfigError:
        sound = False
    if sound:
        print("limithop: %s" % why, file=sys.stderr)
        tool = REGISTRY[acc["tool"]]
        try:
            tool.prepare(acc)  # Checks the login like a supervised run does.
        except (ConfigError, OSError) as e:
            why = e
        else:
            print(L("[limithop] Starting %s without supervision (no hopping) until the config is fixed.") % a.account, file=sys.stderr, flush=True)
            argv = tool.argv(acc, a.args)
            try:
                os.execvpe(argv[0], argv, tool.env(acc))
            except OSError as e:
                raise ConfigError(L("Could not start %s: %s") % (a.account, e))
    named = acc.get("tool") if isinstance(acc, dict) else None
    name = named if named in TOOLS else a.account if a.account in TOOLS else "claude"
    raise ConfigError("%s\n%s" % (why, L("To start the tool without limithop, with its default login: command %s") % name))


def cmd_open(a) -> int:
    if os.name == "nt":
        raise ConfigError(L("Automatic switching does not work on Windows yet. Run it inside WSL."))
    try:
        launch.open_session(load(), a.account, a.cwd or os.getcwd(), a.launcher)
    except ConfigError as e:  # The menu bar shows no output, so say it where the user sees it.
        notify("limithop", str(e))
        raise
    return 0


def cmd_next(a) -> int:
    from .run import CHECK, CONTINUE, handoff_prompt, run
    cfg, cwd = load(), os.getcwd()
    ses = core.sessions_for(cfg, cwd)
    if not ses:
        print(L("No session to continue in this folder: ") + cwd)
        return 1
    print(L("Sessions to continue:"))
    for i, x in enumerate(ses, 1):
        print(" %d) %s%s  %-6s %s" % (i, L("[blocked] ") if x["blocked"] else "", time.strftime("%m/%d %H:%M", time.localtime(x["at"])), x["tool"], x["last"]))
    i = _pick(L("Number"), len(ses))
    if i is None:
        return 1
    s, ctx, names = ses[i], context_of(cfg, cwd), list(cfg["contexts"])
    if not ctx and names:
        k = _pick(L("Context of this folder ") + " ".join("%d)%s" % (j, cfg["contexts"][c]["label"]) for j, c in enumerate(names, 1)), len(names))
        if k is None:
            return 1
        ctx = names[k]
    acc = s["account"] if s["account"] in cfg["accounts"] else None
    if not acc:  # Only one account for this tool, so it must be that one.
        same = [n for n, x in cfg["accounts"].items() if x["tool"] == s["tool"]]
        acc = same[0] if len(same) == 1 else None
    core.refresh(cfg, 300)
    opts = core.manual_options(cfg, ctx, acc, s["model"])
    if not acc:  # Account unknown: accounts of the same tool resume the chat instead of reading a memo.
        for o in opts:
            if cfg["accounts"][o["account"]]["tool"] == s["tool"]:
                o.update(kind="account", label=L("Continue with %s") % o["account"])
    if not opts:
        print(core.why_no_options(cfg, ctx, acc, s["model"]))
        return 1
    print(L("\nHow do you want to continue?"))
    for j, o in enumerate(opts, 1):
        print(L(" %d) %s  [%d%% used]") % (j, o["label"], o["used"]))
    j = _pick(L("Number (Enter to quit)"), len(opts))
    if j is None:
        return 1
    o, t = opts[j], REGISTRY[s["tool"]]
    print(L("Close the original session window if it is still open (one chat used in two places gets mixed up)."))
    shared = o["kind"] == "model" or any(x[0] == s["sid"] for x in t.sessions(cfg["accounts"][o["account"]], cwd))
    if o["kind"] != "tool" and shared:
        return run(cfg, o["account"], model=o["model"], resume=s["sid"], prompt=CONTINUE if s["blocked"] else None)
    memo = core.write_handoff(cfg, t, cwd, s["sid"], s["transcript"], "next", ctx=ctx)
    return run(cfg, o["account"], model=o["model"], prompt=handoff_prompt(memo, CHECK))


def cmd_hook(a) -> int:
    try:  # A hook error must never block the user's work.
        from .hook import handle
        r = handle(a.tool, json.load(sys.stdin))
        if r:
            print(json.dumps(r, ensure_ascii=False))
    except Exception as e:
        print("limithop hook: %s: %s" % (type(e).__name__, e), file=sys.stderr)
    return 0


def cmd_mcp(a) -> int:
    if a.action:
        print("\n".join(install.mcp(load(), a.action == "install")) or L("Nothing to remove."))
        return 0
    from .mcp import serve
    return serve()


# ---------- doctor ----------

def _shell_has_the_line() -> bool:
    """Whether the shell that runs us has read the shell line. A function in a pipeline or $(…) runs in a forked copy of
    that shell, which has the same command line. Another shell started from it does not."""
    marker, parent = os.environ.get("LIMITHOP_SHELL", ""), os.getppid()
    if marker == str(parent):
        return True
    if not marker.isdigit():
        return False
    try:
        out = subprocess.run(["ps", "-ww", "-o", "pid=,ppid=,args=", "-p", "%d,%s" % (parent, marker)],
                             capture_output=True, text=True, errors="replace", timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    rows = {f[0]: f[1:] for f in (line.split(None, 2) for line in out.splitlines()) if len(f) == 3}
    ours, shell = rows.get(str(parent)), rows.get(marker)
    return bool(ours and shell) and ours == [marker, shell[1]]


def cmd_doctor(a) -> int:
    bad = 0

    def show(ok, text, fix=""):
        nonlocal bad
        bad += not ok
        print("%s %s%s" % (L("ok  ") if ok else L("FAIL"), text, "" if ok else " → " + fix))
    cfg = load()
    show(True, L("config %s (%d accounts)") % (CONFIG, len(cfg["accounts"])))
    shell = shellrc.plan()
    state = shell["state"] if shell else ""
    # The shell line defines a limithop command of its own.
    show(bool(shutil.which("limithop")) or state == "current" and not shell["why"], L("limithop command"), L("add ~/.local/bin to PATH"))
    for t in sorted({x["tool"] for x in cfg["accounts"].values()}):
        show(bool(binary(t)), L("%s installed") % t, L("install %s or remove it from the config") % t)
    show(bool(shutil.which("ps")), L("ps command"), L("install procps (automatic switching needs it)"))
    for p, ok in install.installed(cfg).items():
        show(ok, L("hook %s") % p, L("run limithop init again (and limithop mcp install, if you use it)"))
    if shell:
        text = {"current": L("in %s"), "old": L("an old one in %s → run limithop init"), "other": L("a hand-written one for %s, not checked"),
                "missing": L("not in %s → run limithop init")}[state] % shell["file"]
        if shell["why"]:
            text = "%s: %s" % (shell["file"], shell["why"])
        active = state == "current" and not shell["why"]
        if active and not _shell_has_the_line():  # Also a script or an agent: only a note.
            active, text = False, L("in %s, but not active in this terminal: open a new one") % shell["file"]
        print(L("%s shell line: %s") % (L("ok  ") if active else L("note"), text))
    for note in _name_notes(cfg):
        print("%s %s" % (L("note"), note))
    if not (STATE_DIR / "mcp.json").exists():
        print("%s %s" % (L("note"), L("MCP server not registered (optional: limithop mcp install)")))
    cache = core.refresh(cfg)
    for n in cfg["accounts"]:
        e = cache.get(n) or {}
        show(bool(e.get("rows")) and not e.get("failed"), L("%s usage lookup") % n, L("log in to this account again"))
    if any(x["tool"] == "codex" for x in cfg["accounts"].values()):
        state = install.codex_hooks(cfg)
        text = {"ran": L("have run"), "never": L("never ran yet → trust limithop in codex /hooks, then send a prompt there"),
                "stale": L("not since they were last written → trust them again in /hooks, then send a prompt there")}[state]
        print(L("%s Codex hooks: %s") % (L("ok  ") if state == "ran" else L("note"), text))
    for d in RUNS.glob("*"):  # Clean up run folders left behind by a killed process.
        try:
            os.kill(int(d.name.split("-")[0]), 0)
        except ProcessLookupError:
            shutil.rmtree(d, ignore_errors=True)
        except (ValueError, PermissionError):
            pass
    return 1 if bad else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="limithop", description=L("Watch AI coding tool limits and hop to the next model or tool before you get stuck."))
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, text):
        s = sub.add_parser(name, help=text)
        s.set_defaults(fn=fn)
        return s
    s = cmd("init", cmd_init, L("create the config, add hooks and the shell line"))
    s.add_argument("--yes", action="store_true", help=L("use defaults without asking"))
    s.add_argument("--shell", action="store_true", help=L("with --yes: also add the line to your shell file"))
    s = cmd("run", cmd_run, L("run a tool with an account (with automatic switching)"))
    s.add_argument("account")
    s.add_argument("args", nargs=argparse.REMAINDER)
    s = cmd("open", cmd_open, L("open a new session of an account in a terminal app"))
    s.add_argument("account")
    s.add_argument("--cwd", help=L("folder to start in (default: this one)"))
    s.add_argument("--with", dest="launcher", help=L("iterm, herdr, terminal or one of your launchers"))
    cmd("next", cmd_next, L("pick a session of this folder and continue it with another model, tool or account"))
    s = cmd("status", cmd_status, L("usage per account"))
    s.add_argument("--json", action="store_true")
    s.add_argument("--cached", action="store_true", help=L("do not look up fresh values"))
    s.add_argument("--cwd")
    cmd("doctor", cmd_doctor, L("check the installation"))
    cmd("shell-init", cmd_shell, L("print shell commands: eval \"$(PYTHONPATH= limithop shell-init)\""))
    cmd("menubar", cmd_menubar, L("output for SwiftBar and xbar"))
    s = cmd("config", cmd_config, L("show the config, or set <key> <value>"))
    s.add_argument("action", choices=("show", "set"))
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?")
    cmd("refresh", cmd_refresh, L("look up usage now")).add_argument("--if-older", type=int, default=0)
    cmd("hook", cmd_hook, L("internal: called by the tools' hooks")).add_argument("tool", choices=TOOLS)
    cmd("mcp", cmd_mcp, L("MCP server; install or remove registers it with your tools")).add_argument("action", nargs="?", choices=("install", "remove"))
    cmd("uninstall", cmd_uninstall, L("remove the hooks"))
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = None
    if argv[:1] == ["run"] and len(argv) > 1 and not argv[1].startswith("-"):
        # Tool arguments bypass argparse, which would swallow a -- typed by the user.
        rest, argv = argv[2:], argv[:2]
        rest = rest[1:] if rest[:1] == ["--"] else rest
    if os.name == "nt":  # The tray always reads UTF-8.
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    a = p.parse_args(argv)
    if rest is not None:
        a.args = rest
    try:
        return a.fn(a)
    except ConfigError as e:
        print("limithop: %s" % e, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
