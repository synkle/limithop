"""Everything that differs between tools: usage lookup, launch command, transcripts, hook input and output."""
from __future__ import annotations

import calendar
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .i18n import L
from .base import HOME, SESSIONS, STATE_DIR, ConfigError, read_json, real, write_json

EXTRA_PATH = [str(HOME / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
CLAUDE_LINE = re.compile(r"^Current (.+?): (\d+)% used(?:.*?resets (.+?))?(?: \([^)]*\))?$")
CWD = re.compile(r'"cwd":\s*("(?:[^"\\]|\\.)*")')
LIMIT = re.compile(r"hit your .*(?:limit|budget)|usage limit|out of usage credits|limit reached|quota (?:reached|exhausted)|RESOURCE_EXHAUSTED", re.I)
# Words of the pattern above about something else: a temporary 429, or how long one answer or conversation may get.
NOT_USAGE = re.compile(r"not your usage limit|(?:context|tool[ -]call|turn|step|recursion|iteration)s? limit reached", re.I)
# The length of one answer or a burst of requests, unless a usage window or a reset is named.
ONE_OFF = re.compile(r"(?:tokens?|rate) limit reached", re.I)
# A rate that passes in seconds or a few minutes, unless a usage window is named as well.
SHORT = re.compile(r"per[ -]minute|retry (?:in|after) (?:\d+(?:\.\d+)? ?ms\b|\d{1,3}(?:\.\d+)? ?(?:s|sec|seconds?)\b|[1-9](?:m(?:[\d.]+s)?| ?(?:min|minutes?))\b)", re.I)
WINDOW = re.compile(r"(?:daily|weekly|monthly|5-hour|session)(?: \w+)? limit", re.I)
RESETS = re.compile(r"\bresets\b", re.I)


def binary(name: str) -> str | None:
    return shutil.which(name, path=os.pathsep.join([os.environ.get("PATH", "")] + EXTRA_PATH))


def _scan(path: str) -> list:
    try:
        with os.scandir(path) as entries:
            return list(entries)
    except OSError:
        return []


def says_limit(text: str) -> bool:
    window = WINDOW.search(text)
    if SHORT.search(text) and not window:
        return False
    text = NOT_USAGE.sub("", text)
    return bool(LIMIT.search(text if window or RESETS.search(text) else ONE_OFF.sub("", text)))


def stamp(ts) -> str:
    return time.strftime("%m/%d %H:%M", time.localtime(ts)) if ts else ""


def tail(path: str, size: int = 4_000_000) -> list[dict]:
    """Read only the end, so large transcripts stay fast."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - size))
            raw = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return []
    out = []
    for line in raw:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            out.append(d)
    return out


def _texts(content, kinds) -> str:
    if isinstance(content, list):
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") in kinds)
    return (content or "").strip() if isinstance(content or "", str) else ""


class Tool:
    """Usage row: {"name", "used" (%), "resets" (text), "kind"}. kind is main (overall), model (one model) or info (display only)."""
    name = ""
    home_env = ""
    default_home = ""
    batch = ()  # These arguments mean a non-interactive run, which is not supervised.
    # Arguments on relaunch: without value, one value, many values, and dropped ones (session choice, model).
    flags = single = multi = drop_flags = drop_single = ()
    bypass = ()  # Arguments that skip every permission check.
    alone = ""  # Keeps the tool out of its shared background server, where the tool has one.
    server = ()  # Arguments that ask for that server.

    def home(self, acc: dict) -> str:
        """Without dir in the config, respect the environment variable the user already has."""
        return real(acc.get("dir") or (os.environ.get(self.home_env) if self.home_env else "") or self.default_home)

    def env(self, acc: dict, base: dict | None = None) -> dict:
        env = dict(os.environ if base is None else base)
        env.pop("LIMITHOP_SHELL", None)  # It speaks of the user's shell, not of anything the tool starts.
        if self.home_env:
            env.pop(self.home_env, None)
            if self.home(acc) != real(self.default_home):
                env[self.home_env] = self.home(acc)
        return env

    def clean_env(self, acc: dict) -> dict:
        """For lookups: keep settings and keys of the surrounding session out."""
        base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "CODEX", "OPENAI", "LIMITHOP_RUN"))}
        base["PATH"] = os.pathsep.join([base.get("PATH", "")] + EXTRA_PATH)
        return self.env(acc, base)

    def interactive(self, args: list[str]) -> bool:
        args = args[:args.index("--")] if "--" in args else args
        return not any(a in self.batch or a.split("=")[0] in self.batch for a in args)

    def carry(self, args: list[str]) -> list[str] | None:
        """Arguments to keep on relaunch (permissions, folders…), without the first prompt. None for unknown arguments: never drop one silently."""
        out, i = [], 0
        while i < len(args):
            a, name = args[i], args[i].split("=")[0]
            if a == "--":
                break
            i += 1
            if not a.startswith("-"):
                continue
            values = []
            if "=" not in a:
                if name in self.single + self.drop_single and i < len(args):
                    values, i = [args[i]], i + 1
                elif name in self.multi:
                    while i < len(args) and not args[i].startswith("-"):
                        values.append(args[i])
                        i += 1
            if name in self.drop_flags + self.drop_single:
                continue
            if name not in self.flags + self.single + self.multi + self.bypass:
                return None
            out += [a, *values]
        return out

    def ready(self, acc: dict) -> str:
        """Empty if it can take over, otherwise the reason. Checked before the session is ended."""
        return "" if binary(self.name) else L("%s is not installed.") % self.name

    def store(self, acc: dict) -> str:
        """Where the session records are. Accounts with the same store cannot be told apart by them."""
        return self.home(acc)

    def folders(self, acc: dict):
        """(time, folder) of recent sessions a person started, newest first."""
        return iter(())

    def supervised_args(self) -> list[str]:
        """In a shared background server, hooks run in a process unrelated to this run and could not request a switch."""
        if not self.alone:
            return []
        try:  # agy prints its help on stderr.
            r = subprocess.run([binary(self.name) or self.name, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            text = (r.stdout or "") + (r.stderr or "")
            why = L("exit code %d") % r.returncode if r.returncode else "" if text.strip() else L("no output")
        except (OSError, subprocess.TimeoutExpired) as e:
            why = e
        if why:
            print(L("[limithop] Could not check %s (%s). This session may not be able to hop.") % (self.name, why))
            return []
        return [self.alone] if re.search(re.escape(self.alone) + r"(?![\w-])", text) else []

    def flag_name(self, arg: str) -> str:
        return arg.split("=")[0]

    def wants_server(self, args: list[str]) -> str:
        """The argument that asks for the shared server: its flag, or the flag against it set to false. Empty if none."""
        for a in args[:args.index("--")] if "--" in args else args:
            if a.startswith("-"):
                name, on = self.flag_name(a), a.partition("=")[2] not in ("0", "f", "F", "false", "FALSE", "False")
                if name in self.server and on or name == self.alone and not on:
                    return a
        return ""

    def argv(self, acc: dict, args: list[str], model=None, resume=None, prompt=None) -> list[str]:
        raise NotImplementedError

    def usage(self, acc: dict) -> list[dict]:
        raise NotImplementedError

    def prepare(self, acc: dict) -> None:
        pass

    def limit_reached(self, transcript: str) -> bool:
        return False

    def model_since(self, transcript: str, offset: int) -> str:
        """Model of the last answer after byte offset. Codex and agy report it in the hook instead."""
        return ""


class Claude(Tool):
    name, home_env, default_home = "claude", "CLAUDE_CONFIG_DIR", "~/.claude"
    batch = ("-p", "--print", "--version", "-v", "--help", "-h", "auth", "mcp", "plugin", "update", "doctor", "config",
             "setup-token", "install", "agents", "--bg", "--background", "--cloud", "--teleport", "--desktop", "--tmux")
    flags = ("--verbose", "--ide", "--chrome", "--no-chrome", "--strict-mcp-config", "--disable-slash-commands", "--brief", "--restricted",
             "--allow-dangerously-skip-permissions", "--ax-screen-reader", "--safe-mode")
    single = ("--permission-mode", "--settings", "--setting-sources", "--append-system-prompt", "--system-prompt", "--agent", "--agents",
              "--effort", "--plugin-dir", "--plugin-url", "--fallback-model", "--autocompact", "--debug-file")
    multi = ("--add-dir", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools", "--mcp-config", "--tools", "--betas")
    drop_flags = ("--continue", "-c", "--fork-session")
    drop_single = ("--resume", "-r", "--model", "--session-id", "--name", "-n", "--from-pr")
    bypass = ("--dangerously-skip-permissions",)
    shared = ("CLAUDE.md", "settings.json", "agents", "commands", "skills", "plugins", "projects")

    def argv(self, acc, args, model=None, resume=None, prompt=None):
        out = [binary("claude") or "claude", *acc.get("args", [])]
        if resume:
            out += ["--resume", resume]
        if model:
            out += ["--model", model]
        return out + list(args) + (["--", prompt] if prompt else [])

    def profile(self, acc) -> Path:
        h = self.home(acc)
        return HOME / ".claude.json" if h == real(self.default_home) else Path(h) / ".claude.json"

    def email(self, acc) -> str:
        return ((read_json(self.profile(acc), {}) or {}).get("oauthAccount") or {}).get("emailAddress", "")

    def share(self, acc):
        """A separate profile shares instructions, settings and transcripts with the main one. Only the login is its own."""
        h, main = Path(self.home(acc)), Path(real(self.default_home))
        if h == main or not acc.get("share", True):
            return
        h.mkdir(parents=True, exist_ok=True, mode=0o700)
        for item in self.shared:
            if (main / item).exists() and not os.path.lexists(h / item):
                (h / item).symlink_to(main / item)
        src, path = read_json(HOME / ".claude.json"), self.profile(acc)
        if not isinstance(src, dict):
            return
        dst = read_json(path) if path.exists() else {k: src[k] for k in ("hasCompletedOnboarding", "lastOnboardingVersion") if k in src}
        if not isinstance(dst, dict):
            return  # Leave a file alone while it is being written or broken.
        have = dst.get("mcpServers") or {}
        missing = {k: v for k, v in (src.get("mcpServers") or {}).items() if k not in have}
        if missing or not path.exists():  # Only add missing servers. Never remove or replace the profile's own.
            write_json(path, dict(dst, mcpServers=dict(have, **missing)))

    def ready(self, acc):
        why = super().ready(acc)
        if not why and acc.get("email") and self.email(acc) != acc["email"]:
            why = L("%s needs to log in.") % acc["email"]
        return why

    def prepare(self, acc):
        try:
            self.share(acc)
        except OSError as e:  # Shared settings are a convenience. The tool can start without them.
            print(L("[limithop] Could not share the main profile with this account (%s).") % e)
        want = acc.get("email")
        if want and self.email(acc) != want:
            print(L("[%s] Login needed. Log in to this account in the browser.") % want, flush=True)
            subprocess.run([binary("claude") or "claude", "auth", "login", "--email", want], env=self.env(acc))
            if self.email(acc) != want:
                raise ConfigError(L("Expected account %s but got: %s") % (want, self.email(acc) or L("not logged in")))

    def usage(self, acc):
        out = subprocess.run([binary("claude") or "claude", "-p", "/usage", "--output-format", "json", "--no-session-persistence",
                              "--strict-mcp-config", "--setting-sources", ""], env=self.clean_env(acc), cwd=str(STATE_DIR),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60).stdout
        rows = []
        for m in filter(None, map(CLAUDE_LINE.match, json.loads(out)["result"].splitlines())):
            n, p, t = m.groups()
            name = "5h" if n.startswith("session") else "week" if "all models" in n else re.sub(r"week \((.+)\)", r"\1", n)
            rows.append({"name": name, "used": int(p), "resets": self._reset(t or ""),
                         "kind": "main" if name in ("5h", "week") else "model"})
        return rows

    @staticmethod
    def _reset(t):  # "Mar 10 at 9pm" -> "03/10 21:00"; unknown formats stay as they are.
        # Claude adds the year to a date in another year: "Jan 1, 2027 at 9am". Without it, 2000 allows Feb 29.
        for text, f in [x for at in ("%I%p", "%I:%M%p") for x in (("2000 " + t, "%Y %b %d at " + at), (t, "%b %d, %Y at " + at))]:
            try:
                return datetime.strptime(text, f).strftime("%m/%d %H:%M")
            except ValueError:
                pass
        return t

    def event(self, d):
        kind = {"SessionStart": "start", "UserPromptSubmit": "prompt", "StopFailure": "limit", "Stop": "stop"}.get(d.get("hook_event_name"))
        err = str(d.get("last_assistant_message") or d.get("error_details") or "")
        if kind == "limit" and not (d.get("error") == "billing_error" or (d.get("error") == "rate_limit" and says_limit(err))):
            kind = None  # A temporary 429 is not a usage limit.
        tr = d.get("transcript_path") or ""
        entry = os.environ.get("CLAUDE_CODE_ENTRYPOINT", "")
        return {"type": kind, "sid": d.get("session_id"), "cwd": d.get("cwd"), "transcript": tr, "source": d.get("source"),
                "prompt": d.get("prompt") or "", "attachments": bool(d.get("attachments")), "error": err, "model": d.get("model") or "", "mode": d.get("permission_mode") or "",
                "unattended": bool(d.get("agent_id")) or entry.startswith("sdk"),
                "home": tr.split("/projects/")[0] if "/projects/" in tr else os.environ.get(self.home_env) or self.default_home}

    def read(self, transcript):
        asks, says, model, entry = [], [], "", ""
        for d in tail(transcript):
            entry = d.get("entrypoint") or entry
            if d.get("isSidechain") or d.get("isMeta") or d.get("type") not in ("user", "assistant"):
                continue
            msg = d.get("message") or {}
            t = re.sub(r"<(system-reminder|task-notification)>.*?</\1>", "", _texts(msg.get("content"), ("text",)), flags=re.S).strip()
            if d["type"] == "user":
                if t and not t.startswith(("<command-", "<local-command", "Caveat:", "[Request interrupted", "<teammate-message",
                                           "This session is being continued")):
                    asks.append(t)
            elif not d.get("isApiErrorMessage"):
                m = msg.get("model") or ""
                model = m if m and not m.startswith("<") else model
                if t:
                    says.append(t)
        return {"asks": asks, "says": says, "model": model, "unattended": entry.startswith("sdk")}

    def model_since(self, transcript, offset):
        try:
            size = os.path.getsize(transcript) - offset
        except OSError:
            return ""
        model = ""
        for d in tail(transcript, min(size, 4_000_000)) if size > 0 else []:
            m = (d.get("message") or {}).get("model") if d.get("type") == "assistant" and not d.get("isSidechain") else ""
            model = m if m and not m.startswith("<") else model
        return model

    def sessions(self, acc, cwd):
        folder = Path(self.home(acc)) / "projects" / re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd))
        return [(p.stem, str(p.resolve())) for p in folder.glob("*.jsonl")]

    def store(self, acc):
        return real(os.path.join(self.home(acc), "projects"))

    def folders(self, acc):
        newest = []
        for d in _scan(self.store(acc)):
            files = [(f.stat().st_mtime, f.path) for f in _scan(d.path) if f.name.endswith(".jsonl") and f.is_file()]
            if files:
                newest.append(max(files))
        for at, path in sorted(newest, reverse=True):
            try:  # The folder name cannot be turned back into a path, so read it from the start of the transcript.
                with open(path, "rb") as f:
                    head = f.read(262_144).decode("utf-8", "replace")
            except OSError:
                continue
            m = CWD.search(head)
            if m and '"entrypoint":"sdk' not in head:
                yield at, json.loads(m.group(1))

    def message(self, text):
        return {"systemMessage": text}

    def block(self, text):
        return {"decision": "block", "reason": text, "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}}


class Codex(Tool):
    name, home_env, default_home = "codex", "CODEX_HOME", "~/.codex"
    batch = ("exec", "e", "review", "login", "logout", "mcp", "plugin", "app-server", "remote-control", "app", "completion",
             "update", "doctor", "sandbox", "debug", "queue", "archive", "delete", "unarchive", "features", "help", "exec-server",
             "agents", "migrate-rollouts", "migrate-nfs-db", "--version", "-V", "--help", "-h", "--cloud", "--remote")
    flags = ("--oss", "--search", "--no-alt-screen", "--strict-config", "--approve-for-me", "--no-daemon")
    single = ("-c", "--config", "--enable", "--disable", "--local-provider", "-p", "--profile", "-s", "--sandbox", "-C", "--cd", "--add-dir",
              "-a", "--ask-for-approval")
    drop_flags = ("--last", "--all")
    drop_single = ("-m", "--model", "-i", "--image")
    bypass = ("--dangerously-bypass-approvals-and-sandbox", "--yolo")
    alone = "--no-daemon"

    def argv(self, acc, args, model=None, resume=None, prompt=None):
        out = [binary("codex") or "codex"] + (["resume"] if resume else []) + list(acc.get("args", []))
        if model:
            out += ["-m", model]
        return out + list(args) + (["--"] if resume or prompt else []) + ([resume] if resume else []) + ([prompt] if prompt else [])

    def usage(self, acc):
        p = subprocess.Popen([binary("codex") or "codex", "app-server"], env=self.clean_env(acc), cwd=str(STATE_DIR), text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        timer = threading.Timer(40, p.kill)
        timer.start()

        def send(o):
            p.stdin.write(json.dumps(o) + "\n")
            p.stdin.flush()
        res = None
        try:
            send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "limithop", "version": "0.1"}}})
            for line in p.stdout:
                d = json.loads(line)
                if d.get("id") == 1:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/rateLimits/read"})
                elif d.get("id") == 2:
                    res = d["result"]
                    break
        finally:
            timer.cancel()
            p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()
        rows = []
        for key, lim in ((res or {}).get("rateLimitsByLimitId") or {"codex": (res or {}).get("rateLimits") or {}}).items():
            for w in (lim.get("primary"), lim.get("secondary")):
                if w:
                    mins = w.get("windowDurationMins") or 0
                    n = "week" if mins == 10080 else "%dh" % (mins // 60)
                    rows.append({"name": n if key == "codex" else "%s %s" % (lim.get("limitName") or key, n), "used": round(w["usedPercent"]),
                                 "resets": stamp(w.get("resetsAt")), "kind": "main" if key == "codex" else "info"})
        return rows

    def event(self, d):
        tr = d.get("transcript_path") or ""
        kind = {"SessionStart": "start", "UserPromptSubmit": "prompt", "Stop": "stop"}.get(d.get("hook_event_name"))
        if kind == "stop" and self.limit_reached(tr):
            kind = "limit"
        return {"type": kind, "sid": d.get("session_id"), "cwd": d.get("cwd"), "transcript": tr, "source": d.get("source"),
                "prompt": d.get("prompt") or "", "attachments": False, "error": "", "model": d.get("model") or "", "mode": d.get("permission_mode") or "",
                "unattended": bool(d.get("agent_id")), "home": os.environ.get(self.home_env) or self.default_home}

    def limit_reached(self, transcript):
        """True only if the last limit record is full and no turn is in progress."""
        full = running = False
        for d in tail(transcript, 300_000):
            p = d.get("payload") or {}
            if d.get("type") != "event_msg" or not isinstance(p, dict):
                continue
            if p.get("type") == "token_count" and isinstance(p.get("rate_limits"), dict):
                r = p["rate_limits"]
                if r.get("limit_id") in (None, "codex"):
                    full = self._full(r)
            elif p.get("type") == "task_started":
                running = True
            elif p.get("type") in ("task_complete", "turn_aborted", "error"):
                running = False
        return full and not running

    @staticmethod
    def _full(limits):
        """A window at 100% that has not reset since. Without one, what Codex says was reached.

        With credits left, Codex may go on at 100%. limithop still hops, on purpose.
        """
        windows = [w for w in (limits.get("primary"), limits.get("secondary")) if isinstance(w, dict)]

        def over(w):
            return isinstance(w.get("resets_at"), (int, float)) and w["resets_at"] <= time.time()
        full = [w for w in windows if isinstance(w.get("used_percent"), (int, float)) and w["used_percent"] >= 100]
        if full or windows and all(map(over, windows)):
            return not all(map(over, full or windows))
        return bool(limits.get("rate_limit_reached_type"))

    def read(self, transcript):
        asks, says, model = [], [], ""
        for d in tail(transcript):
            p = d.get("payload") or {}
            if d.get("type") == "turn_context":
                model = p.get("model") or model
            if d.get("type") != "response_item" or p.get("type") != "message":
                continue
            t = _texts(p.get("content"), ("input_text", "output_text"))
            if p.get("role") == "assistant" and t:
                says.append(t)
            elif p.get("role") == "user" and t and not t.startswith(("<", "# AGENTS.md")):
                asks.append(t)
        return {"asks": asks, "says": says, "model": model, "unattended": self._meta(transcript).get("source") == "exec"}

    @staticmethod
    def _meta(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.loads(f.readline()).get("payload") or {}
        except (OSError, ValueError, TypeError):
            return {}

    def sessions(self, acc, cwd):
        out, since = [], time.time() - 14 * 86400
        for p in glob.glob(self.home(acc) + "/sessions/*/*/*/rollout-*.jsonl"):
            if os.path.getmtime(p) > since:
                m = self._meta(p)
                if m.get("id") and m.get("source") != "exec" and isinstance(m.get("source"), str) and real(m.get("cwd") or "/") == real(cwd):
                    out.append((m["id"], p))
        return out

    def store(self, acc):
        return real(os.path.join(self.home(acc), "sessions"))

    def folders(self, acc):
        found = []
        for p in glob.glob(glob.escape(self.store(acc)) + "/*/*/*/rollout-*.jsonl"):
            try:
                found.append((os.path.getmtime(p), p))
            except OSError:
                pass
        for at, p in sorted(found, reverse=True):
            m = self._meta(p)
            if m.get("cwd") and isinstance(m.get("source"), str) and m["source"] != "exec":
                yield at, m["cwd"]

    def message(self, text):
        return {"systemMessage": text}

    def block(self, text):
        return {"decision": "block", "reason": text}


class Agy(Tool):
    name, default_home = "agy", "~/.gemini/antigravity-cli"
    batch = ("-p", "--print", "--prompt", "--hub", "--remote-agent", "acp", "agent", "agents", "changelog", "conversations", "help",
             "install", "login", "logout", "mcp", "mic-serve", "models", "plugin", "plugins", "remote-control", "server", "update", "usage",
             "agentview", "--help", "--version")
    flags = ("--sandbox", "--new-project", "--disable-slash-commands", "--no-server", "-no-server")
    single = ("--add-dir", "--agent", "--effort", "--mode", "--project", "--settings", "--log-file")
    drop_flags = ("-c", "--continue")
    drop_single = ("--conversation", "-r", "--resume", "--model", "-i", "--prompt-interactive")
    bypass = ("--dangerously-skip-permissions",)
    alone, server = "--no-server", ("--server",)

    def flag_name(self, arg):
        """agy takes its flags with one dash too."""
        return super().flag_name("-" + arg if arg.startswith("-") and not arg.startswith("--") else arg)

    def argv(self, acc, args, model=None, resume=None, prompt=None):
        out = [binary("agy") or "agy", *acc.get("args", [])]
        if resume:
            out += ["--conversation", resume]
        if model:
            out += ["--model", model]
        return out + list(args) + (["--prompt-interactive=" + prompt] if prompt else [])

    def usage(self, acc):
        out = subprocess.run([binary("agy") or "agy", "usage", "--json"], env=self.clean_env(acc), cwd=str(STATE_DIR),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60).stdout
        rows = []
        for g in json.loads(out)["command"]["data"]["groups"]:
            gemini = g["name"].startswith("Gemini")
            for b in g["buckets"]:
                t = b.get("reset_time")
                ts = calendar.timegm(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ")) if t else 0
                rows.append({"name": ("Gemini " if gemini else "Cl/GPT ") + ("week" if b["window"] == "weekly" else b["window"]),
                             "used": round((1 - b["remaining_fraction"]) * 100), "resets": stamp(ts), "kind": "main" if gemini else "info"})
        return rows

    def event(self, d):
        name = d.get("hookEventName")
        kind = {"SessionStart": "start", "PreInvocation": "prompt", "Stop": "stop"}.get(name)
        err = str(d.get("error") or "")
        if name == "Stop" and d.get("terminationReason") == "ERROR" and says_limit(err):
            kind = "limit"
        ask = re.sub(r"</?USER_REQUEST>", "", d.get("lastUserInput") or "").strip()
        if kind == "prompt" and d.get("invocationNum"):
            kind = None  # Second and later model calls within one prompt.
        cwd = d.get("cwd") or (d.get("workspacePaths") or [""])[0]
        return {"type": kind, "sid": d.get("conversationId"), "cwd": cwd, "transcript": d.get("transcriptPath") or "", "source": None,
                "prompt": ask, "attachments": False, "error": err, "model": d.get("modelName") or "", "mode": "",
                "unattended": d.get("rootConversationId") not in (None, "", d.get("conversationId")), "home": self.default_home}

    def read(self, transcript):
        asks, says, model = [], [], ""
        for d in tail(os.path.expanduser(transcript)):
            t = d.get("content") if isinstance(d.get("content"), str) else ""
            if d.get("type") == "USER_INPUT":
                m = re.search(r"<USER_REQUEST>(.*?)(?:</USER_REQUEST>|$)", t, re.S)
                asks.append((m.group(1) if m else t).strip())
            elif d.get("type") == "PLANNER_RESPONSE":
                model = d.get("model") or model
                if t.strip():
                    says.append(t.strip())
        return {"asks": [a for a in asks if a], "says": says, "model": model, "unattended": False}

    def sessions(self, acc, cwd):
        """agy transcripts do not record the folder, so use what the hook saved."""
        out = []
        for p in SESSIONS.glob("agy-*.json"):
            s = read_json(p, {})
            if s.get("cwd") and real(s["cwd"]) == real(cwd):
                out.append((s["sid"], os.path.expanduser(s["transcript"])))
        return out

    def folders(self, acc):
        found = []
        for p in SESSIONS.glob("agy-*.json"):
            cwd = (read_json(p, {}) or {}).get("cwd")
            if cwd:
                found.append((p.stat().st_mtime, cwd))
        yield from sorted(found, reverse=True)

    def message(self, text):
        return None  # There is no warning area only the user sees, so a system notification is used instead.

    def block(self, text):
        return {"injectSteps": [{"errorMessage": {"userMessage": text}}], "terminationBehavior": "terminate"}


REGISTRY = {t.name: t for t in (Claude(), Codex(), Agy())}


def tool_of(cfg: dict, account: str) -> Tool:
    return REGISTRY[cfg["accounts"][account]["tool"]]
