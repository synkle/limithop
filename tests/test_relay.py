"""python3 -m unittest discover -s tests  (no packages or real accounts needed)"""
import contextlib
import io
import json
import os
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="limithop-test-")))
os.environ.update(HOME=str(TMP / "home"), LIMITHOP_CONFIG_DIR=str(TMP / "c"), LIMITHOP_STATE_DIR=str(TMP / "s"), LIMITHOP_NO_NOTIFY="1", LIMITHOP_LANG="en")
for k in list(os.environ):
    if k.startswith(("CLAUDE", "CODEX")) or k == "LIMITHOP_RUN":
        del os.environ[k]
(TMP / "home").mkdir()
sys.path.insert(0, str(ROOT / "src"))
from limithop import base, cli, core, hook, install, launch, mcp, settings  # noqa: E402
from limithop.tools import REGISTRY  # noqa: E402

WORK = TMP / "work"


def config(**over):
    return dict({
        "accounts": {"a": {"tool": "claude", "dir": "~/.claude"}, "b": {"tool": "claude", "dir": "~/.claude-b"},
                     "codex": {"tool": "codex"}, "agy": {"tool": "agy"}},
        "contexts": {"w": {"label": "Work", "paths": [str(WORK)], "accounts": ["a", "b"], "auto": ["model", "codex", "agy"]}},
        "countdown": 1}, **over)


def put_usage(**accounts):
    """a=(overall, Fable) or codex=overall"""
    cache = {"_at": time.time()}
    for n, v in accounts.items():
        main, fable = v if isinstance(v, tuple) else (v, None)
        rows = [{"name": "week", "used": main, "resets": "", "kind": "main"}]
        if fable is not None:
            rows.append({"name": "Fable", "used": fable, "resets": "", "kind": "model"})
        cache[n] = {"at": time.time(), "rows": rows, "failed": False}
    base.write_json(base.CACHE, cache)


def transcript(model="claude-fable-5-2", sid="s1"):
    p = TMP / "home/.claude/projects/x" / (sid + ".jsonl")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(d, ensure_ascii=False) for d in [
        {"type": "user", "entrypoint": "cli", "message": {"content": "fix the login password=hunter22"}},
        {"type": "assistant", "entrypoint": "cli", "message": {"model": model, "content": [{"type": "text", "text": "halfway done"}]}}]))
    return str(p)


class Base(unittest.TestCase):
    def setUp(self):
        for d in (TMP / "c", TMP / "s", WORK):
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir()
        base.write_json(base.CONFIG, config())
        self.cfg = base.load()
        # Unit tests call the hook directly, so skip the process and install checks (EndToEnd covers them).
        for name in ("_direct", "_child"):
            self.patch(hook, name, lambda *a, **kw: True)
        self.not_ready = set()
        for t in REGISTRY.values():
            self.patch(t, "ready", lambda acc, n=t.name: "missing" if n in self.not_ready else "")

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def supervise(self, account="a", tool="claude"):
        d = base.RUNS / "t"
        base.write_json(d / "run.json", {"account": account, "tool": tool, "cwd": str(WORK), "used": {tool: account}, "launch": 1})
        os.environ["LIMITHOP_RUN"] = str(d)
        self.addCleanup(os.environ.pop, "LIMITHOP_RUN", None)
        return d

    def prompt(self, text="next task", sid="s1", **kw):
        return hook.handle("claude", dict({"hook_event_name": "UserPromptSubmit", "session_id": sid, "cwd": str(WORK),
                                           "transcript_path": transcript(sid=sid), "prompt": text}, **kw))


class Config(Base):
    def test_same_tool_twice_in_auto_is_rejected(self):
        c = config()
        c["contexts"]["w"]["auto"] = ["a", "b"]
        with self.assertRaises(base.ConfigError):
            base.validate(c)

    def test_unknown_account_and_bad_thresholds(self):
        c = config()
        c["contexts"]["w"]["accounts"] = ["zzz"]
        self.assertRaises(base.ConfigError, base.validate, c)
        self.assertRaises(base.ConfigError, base.validate, config(warn=95, switch=90))

    def test_context_longest_match(self):
        self.assertEqual(base.context_of(self.cfg, str(WORK / "x/y")), "w")
        self.assertIsNone(base.context_of(self.cfg, str(WORK) + "2"))


class Policy(Base):
    def pick(self, account="a", model="claude-fable-5-2", used=None, ctx="w"):
        o = core.auto_next(self.cfg, ctx, account, model, used or {"claude": "a"})
        return o and (o["kind"], o["account"])

    def test_order(self):
        put_usage(a=(40, 95), b=(1, 1), codex=5, agy=5)
        self.assertEqual(self.pick(), ("model", "a"))
        put_usage(a=(95, 95), b=(1, 1), codex=5, agy=5)
        self.assertEqual(self.pick(), ("tool", "codex"))
        put_usage(a=(95, 95), b=(1, 1), codex=95, agy=5)
        self.assertEqual(self.pick(), ("tool", "agy"))

    def test_never_rotates_to_another_account_of_same_tool(self):
        put_usage(a=(95, 95), b=(1, 1), codex=95, agy=95)
        self.assertIsNone(self.pick())
        # Coming through another tool still returns to this run's account only.
        self.cfg["contexts"]["w"]["auto"] = ["model", "b", "codex"]
        self.assertIsNone(self.pick(account="codex", model="gpt", used={"claude": "a", "codex": "codex"}))

    def test_unknown_folder_stays_in_same_account(self):
        put_usage(a=(95, 95), codex=5)
        self.assertIsNone(self.pick(ctx=None))

    def test_unknown_usage_is_not_a_target(self):
        put_usage(a=(95, 95))
        self.assertIsNone(self.pick())

    def test_blocked_scope(self):
        put_usage(a=(40, 50), codex=5)
        core.mark_blocked("a", "claude-fable-5-2", "You've hit your Fable limit · resets 7pm")
        self.assertTrue(core.is_blocked("a", "claude-fable-5-2"))
        self.assertEqual(self.pick(), ("model", "a"))
        core.mark_blocked("a", "claude-fable-5-2", "You've hit your weekly limit · resets 7pm")
        self.assertEqual(self.pick(), ("tool", "codex"))

    def test_failed_stale_or_missing_target_is_skipped(self):
        put_usage(a=(95, 95), codex=5, agy=5)
        c = base.read_json(base.CACHE)
        c["codex"]["failed"] = True
        base.write_json(base.CACHE, c)
        self.assertEqual(self.pick(), ("tool", "agy"))
        c["agy"]["at"] -= 7200
        base.write_json(base.CACHE, c)
        self.assertIsNone(self.pick())
        put_usage(a=(95, 95), codex=5)
        self.not_ready.add("codex")
        self.assertIsNone(self.pick())

    def test_both_contexts_must_allow(self):
        self.cfg["contexts"]["strict"] = {"label": "s", "paths": [], "accounts": ["a"], "auto": ["model"]}
        put_usage(a=(95, 95), codex=5)
        for start, now in (("strict", "w"), ("w", "strict")):
            self.assertIsNone(core.auto_next(self.cfg, start, "a", "fable", {"claude": "a"}, now))
        self.assertIsNotNone(core.auto_next(self.cfg, "w", "a", "fable", {"claude": "a"}, "w"))

    def test_manual_list_has_other_accounts(self):
        put_usage(a=(95, 95), b=(10, 99), codex=5, agy=5)
        o = core.manual_options(self.cfg, "w", "a", "fable")
        self.assertEqual([x["account"] for x in o], ["codex", "agy", "b"] if o[0]["kind"] == "tool" else ["a", "codex", "agy", "b"])
        self.assertEqual(o[-1]["model"], "opus")  # because b has used up Fable


class Hook(Base):
    def test_threshold_moves_prompt(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        out = self.prompt()
        self.assertEqual(out["decision"], "block")
        r = base.read_json(d / "request.json")
        self.assertEqual((r["option"]["kind"], r["prompt"], r["hit"]), ("model", "next task", False))

    def test_first_prompt_uses_model_from_session_start(self):
        self.supervise()
        put_usage(a=(40, 92), codex=5)
        ev = {"session_id": "new", "cwd": str(WORK), "transcript_path": str(TMP / "none.jsonl")}
        hook.handle("claude", dict(ev, hook_event_name="SessionStart", source="startup", model="claude-fable-5-2"))
        out = hook.handle("claude", dict(ev, hook_event_name="UserPromptSubmit", prompt="do it"))
        self.assertEqual(out["decision"], "block")

    def test_not_supervised_only_warns_once(self):
        put_usage(a=(40, 92), codex=5)
        self.assertIn("systemMessage", self.prompt())
        self.assertIsNone(self.prompt())

    def test_commands_attachments_and_declined_are_not_moved(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        for kw in ({"text": "/usage"}, {"text": "<task-notification>x"}, {"attachments": [{"type": "image"}]}):
            self.assertNotIn("decision", self.prompt(**kw) or {})
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), declined=True))
        self.assertNotIn("decision", self.prompt() or {})
        self.assertFalse((d / "request.json").exists())

    def test_plan_mode_is_not_moved(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        self.prompt(permission_mode="plan")
        self.assertFalse((d / "request.json").exists())
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), bypass=True))
        self.prompt(permission_mode="default")
        self.assertFalse((d / "request.json").exists())
        self.prompt(permission_mode="bypassPermissions")
        self.assertTrue((d / "request.json").exists())

    def test_nested_session_cannot_switch_parent(self):
        d = self.supervise()
        put_usage(a=(40, 10), codex=5)
        self.prompt(sid="s1")
        put_usage(a=(40, 92), codex=5)
        self.assertNotIn("decision", self.prompt(sid="nested") or {})
        self.assertFalse((d / "request.json").exists())

    def test_limit_event(self):
        d = self.supervise()
        put_usage(a=(40, 50), codex=5)
        ev = {"hook_event_name": "StopFailure", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript(), "error": "rate_limit"}
        hook.handle("claude", dict(ev, last_assistant_message="API Error: 429 Too Many Requests"))
        self.assertFalse((d / "request.json").exists())
        hook.handle("claude", dict(ev, last_assistant_message="You've hit your Fable limit · resets 7pm"))
        r = base.read_json(d / "request.json")
        self.assertEqual((r["option"]["model"], r["hit"]), ("opus", True))

    def test_stale_usage_is_ignored(self):
        self.supervise()
        put_usage(a=(99, 99), codex=5)
        c = base.read_json(base.CACHE)
        c["a"]["at"] -= 7200
        base.write_json(base.CACHE, c)
        self.assertIsNone(self.prompt())

    def test_handoff_masks_and_is_private(self):
        p = core.write_handoff(self.cfg, REGISTRY["claude"], str(WORK), "s1", transcript(), "t")
        self.assertNotIn("hunter22", p.read_text())
        self.assertIn("halfway done", p.read_text())
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def next_prompt(self):
        """Run `limithop next` in a folder outside every context, choosing 1 at each menu."""
        other = TMP / "other"
        other.mkdir(exist_ok=True)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(other)
        session = {"tool": "claude", "sid": "s1", "transcript": transcript(), "last": "x", "model": None,
                   "at": time.time(), "account": "a", "blocked": False}
        option = {"kind": "tool", "account": "codex", "model": None, "label": "codex", "used": 0}
        self.patch(core, "sessions_for", lambda *a: [session])
        self.patch(core, "manual_options", lambda *a: [option])
        self.patch(core, "refresh", lambda *a: {})
        self.patch(cli, "_pick", lambda *a: 0)
        with mock.patch("limithop.run.run", return_value=0) as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["next"]), 0)
        return run.call_args[1]["prompt"]

    def test_next_saves_the_memo_under_the_chosen_context(self):
        self.next_prompt()
        self.assertEqual(len(list((base.STATE_DIR / "handoff/w").glob("*.md"))), 1)
        self.assertFalse((base.STATE_DIR / "handoff/unknown").exists())

    def test_next_does_not_claim_the_work_was_interrupted(self):
        prompt = self.next_prompt()
        self.assertNotIn("interrupted", prompt)
        self.assertIn("If there is work left", prompt)

    def test_agy_contract(self):
        self.supervise("agy", "agy")
        put_usage(agy=95, codex=5)
        out = hook.handle("agy", {"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "c1", "rootConversationId": "c1",
                                  "cwd": str(WORK), "transcriptPath": "", "modelName": "gemini", "lastUserInput": "do it"})
        self.assertEqual(out["terminationBehavior"], "terminate")


class Ancestry(unittest.TestCase):
    def test_only_the_supervised_process_counts(self):
        # 1 ← 10 supervisor ← 20 tool ← 30 shell ← 40 nested tool ← 50 shell
        table = {10: (1, False), 20: (10, True), 30: (20, False), 40: (30, True), 50: (40, False), 60: (1, True)}
        self.assertTrue(hook._direct(20, 30, table))
        self.assertFalse(hook._direct(20, 50, table))   # nested session
        self.assertFalse(hook._direct(20, 60, table))   # unrelated process
        table[20], table[25], table[30] = (10, False), (20, True), (25, False)
        self.assertTrue(hook._direct(20, 30, table))    # install wrapped in node
        self.assertIn(os.getpid(), hook._processes())


class CodexLimit(Base):
    def rollout(self, *events):
        p = TMP / "r.jsonl"
        p.write_text("\n".join(json.dumps({"type": "event_msg", "payload": e}) for e in events))
        return REGISTRY["codex"].limit_reached(str(p))

    def test_limit_detection(self):
        full = {"type": "token_count", "rate_limits": {"limit_id": "codex", "primary": {"used_percent": 100.0}, "secondary": None}}
        self.assertTrue(self.rollout({"type": "task_started"}, full, {"type": "task_complete"}))
        self.assertFalse(self.rollout({"type": "task_started"}, full))
        self.assertFalse(self.rollout(dict(full, rate_limits={"limit_id": "codex", "primary": {"used_percent": 60.0}}), {"type": "task_complete"}))


class Settings(Base):
    def test_toggle_and_thresholds(self):
        s = settings.apply
        c = s(config(), "auto.w.codex", "off")
        self.assertEqual(c["contexts"]["w"]["auto"], ["model", "agy"])
        self.assertEqual(s(c, "auto.w.codex", "on")["contexts"]["w"]["auto"], ["model", "agy", "codex"])
        # Only one account per tool ever remains.
        c = s(s(config(), "auto.w.a", "on"), "auto.w.b", "on")
        self.assertEqual(c["contexts"]["w"]["auto"], ["model", "codex", "agy", "b"])
        self.assertEqual((s(config(warn=80, switch=90), "switch", "70")["warn"]), 70)
        self.assertEqual((s(config(warn=80, switch=90), "warn", "95")["switch"]), 95)
        for k, v in (("switch", "0"), ("switch", "abc"), ("auto.w.zzz", "on"), ("auto.x.codex", "on"), ("accounts", "x"), ("auto_switch", "maybe")):
            self.assertRaises(base.ConfigError, s, config(), k, v)

    def test_change_keeps_unrelated_fields(self):
        base.write_json(base.CONFIG, config(note="my note"))
        settings.change("auto_switch", "off")
        c = base.read_json(base.CONFIG)
        self.assertEqual((c["auto_switch"], c["note"]), (False, "my note"))
        self.assertNotIn("handoff_dir", c)

    def test_windows_has_no_unix_modules(self):
        code = ("import sys\nfor m in ('fcntl','termios','tty','pty'): sys.modules[m] = None\n"
                "from limithop.cli import main\nsys.exit(main(['status', '--json', '--cached']))")
        put_usage(a=(40, 92), codex=5)
        r = subprocess.run([sys.executable, "-c", code], env=dict(os.environ, PYTHONPATH=str(ROOT / "src")), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["settings"]["switch"], 90)


class Args(Base):
    def test_carry(self):
        c, x = REGISTRY["claude"].carry, REGISTRY["codex"].carry
        self.assertEqual(c(["--permission-mode", "plan", "--model", "haiku", "--add-dir", "/a", "/b", "--verbose", "first prompt"]),
                         ["--permission-mode", "plan", "--add-dir", "/a", "/b", "--verbose"])
        self.assertEqual(x(["resume", "--last", "-s", "read-only", "--", "-x"]), ["-s", "read-only"])
        self.assertIsNone(c(["--some-new-flag", "v"]))


class Share(Base):
    def test_profile_shares_settings_and_keeps_own_servers(self):
        h = TMP / "home"
        shutil.rmtree(h / ".claude-b", ignore_errors=True)
        (h / ".claude").mkdir(exist_ok=True)
        (h / ".claude/settings.json").write_text('{"model": "x"}')
        (h / ".claude.json").write_text('{"mcpServers": {"main": {}}}')
        install.apply(self.cfg, True)
        self.assertTrue((h / ".claude-b/settings.json").is_symlink())
        p = h / ".claude-b/.claude.json"
        p.write_text('{"mcpServers": {"mine": {}}, "k": 1}')
        REGISTRY["claude"].share(self.cfg["accounts"]["b"])
        self.assertEqual(json.loads(p.read_text()), {"mcpServers": {"mine": {}, "main": {}}, "k": 1})
        (h / ".claude.json").write_text("{broken")
        REGISTRY["claude"].share(self.cfg["accounts"]["b"])
        self.assertIn("mine", json.loads(p.read_text())["mcpServers"])


class Install(Base):
    def test_uninstall_without_config_and_removed_account(self):
        s = TMP / "home/.codex/hooks.json"
        s.parent.mkdir(parents=True, exist_ok=True)
        s.write_text('{"hooks": {}}')
        install.apply(self.cfg, True)
        self.assertIn("limithop", s.read_text())
        install.apply({"accounts": {}}, False)
        self.assertNotIn("limithop", s.read_text())

    def test_roundtrip_keeps_other_hooks(self):
        s = TMP / "home/.claude/settings.json"
        s.parent.mkdir(parents=True, exist_ok=True)
        before = {"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "other"}]}]}}
        s.write_text(json.dumps(before))
        install.apply(self.cfg, True)
        once = json.loads(s.read_text())
        install.apply(self.cfg, True)
        self.assertEqual(json.loads(s.read_text()), once)
        self.assertEqual(len(once["hooks"]["SessionStart"]), 2)
        self.assertTrue(all(install.installed(self.cfg).values()))
        install.apply(self.cfg, False)
        self.assertEqual(json.loads(s.read_text()), before)


class Menubar(Base):
    def title(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["menubar"])
        return buf.getvalue().splitlines()[0]

    def test_logo_numbers_both(self):
        put_usage(a=(40, 10), b=0, codex=5, agy=5)
        self.assertNotIn("templateImage", self.title())
        settings.change("menubar", "logo")
        self.assertTrue(self.title().startswith(" | "))
        self.assertIn("templateImage=iVBOR", self.title())
        settings.change("menubar", "both")
        self.assertIn("40", self.title().split("|")[0])
        self.assertIn("templateImage", self.title())
        self.assertRaises(base.ConfigError, settings.change, "menubar", "x")


class Mcp(Base):
    def call(self, tool, **args):
        r = mcp.answer({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})["result"]
        text = r["content"][0]["text"]
        return text if r["isError"] else json.loads(text)

    def session(self, **usage):
        put_usage(**dict({"a": (10, 10), "b": 0, "codex": 5, "agy": 5}, **usage))
        d = self.supervise()
        base.write_json(d / "child.json", {"launch": 1, "pid": 1})
        base.write_json(d / "session.json", {"launch": 1, "sid": "s1", "transcript": transcript(), "cwd": str(WORK), "mode": ""})
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(WORK)
        return d

    def stop(self):
        return hook.handle("claude", {"hook_event_name": "Stop", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript()})

    def test_stdio(self):
        msgs = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list"}, {"id": 3, "method": "nope"}]
        text = "\n".join(json.dumps(dict(m, jsonrpc="2.0")) for m in msgs) + "\nnot json\n[]\n"
        p = subprocess.run([str(ROOT / "bin/limithop"), "mcp"], input=text, capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, LIMITHOP_PYTHON=sys.executable))
        out = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([x["id"] for x in out], [1, 2, 3, None, None], p.stderr)
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in out[1]["result"]["tools"]}, set(mcp.CALLS))

    def test_usage_lists_allowed_stops_only(self):
        self.session()
        r = self.call("usage")
        self.assertEqual([s["to"] for s in r["hop"]["stops"]], ["model", "codex", "agy"])
        self.assertEqual(r["this_account"], "a")

    def test_hop_waits_for_the_end_of_the_answer(self):
        d = self.session()
        self.assertIn("next", self.call("hop", to="codex", next="finish it"))
        self.assertFalse((d / "request.json").exists())
        self.stop()
        r = base.read_json(d / "request.json")
        self.assertEqual((r["option"]["account"], r["prompt"]), ("codex", "finish it"))

    def test_new_prompt_drops_the_hop(self):
        d = self.session()
        self.call("hop", to="codex")
        self.prompt()
        self.stop()
        self.assertFalse((d / "request.json").exists())

    def test_hop_refuses(self):
        d = self.session(codex=99)
        self.assertIn("Cannot hop to b", self.call("hop", to="b"))  # another account of the same service
        self.assertIn("Cannot hop to codex", self.call("hop", to="codex"))  # full
        base.write_json(d / "session.json", dict(base.read_json(d / "session.json"), mode="plan"))
        self.assertIn("tighter permissions", self.call("hop"))
        shutil.rmtree(d)
        self.assertIn("not started through limithop", self.call("hop"))

    def test_contexts_stay_apart(self):
        self.session()
        self.assertIn("outside the context", self.call("sessions", folder=str(TMP / "home")))

    def test_handoff(self):
        self.session()
        self.patch(REGISTRY["claude"], "sessions", lambda acc, cwd: [("s1", transcript())])
        s = self.call("sessions")["sessions"]
        self.assertEqual([x["session"] for x in s], ["s1"])
        memo = self.call("handoff", session="s1")["memo"]
        self.assertIn("halfway done", memo)
        self.assertNotIn("hunter22", memo)
        self.assertIn("No such session", self.call("handoff", session="../../x"))


FAKE = r'''#!%(py)s
import json, os, subprocess, sys, time
name = os.path.basename(sys.argv[0])
if sys.argv[1:] == ["--help"]:
    print("--no-daemon"); sys.exit(0)
open(%(log)r, "a").write(json.dumps([name] + sys.argv[1:]) + "\n")
def hook(**kw):
    kw.update(session_id="s1", cwd=os.getcwd(), transcript_path=%(tr)r)
    return subprocess.run([%(exe)r, "hook", name], input=json.dumps(kw), capture_output=True, text=True).stdout
if name == "claude" and "--resume" not in sys.argv:
    hook(hook_event_name="SessionStart", source="startup")
    if os.environ.get("FAKE_MCP"):  # The user asks for a hop in the chat. Like Codex, do not pass LIMITHOP_RUN on.
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hop", "arguments": {"to": os.environ["FAKE_MCP"], "next": "finish it"}}}
        env = {k: v for k, v in os.environ.items() if k != "LIMITHOP_RUN"}
        print("MCP", subprocess.run([%(exe)r, "mcp"], input=json.dumps(call) + "\n", env=env, capture_output=True, text=True).stdout)
        time.sleep(1.5); print("STILL HERE", flush=True)  # nothing may happen before the answer ends
        hook(hook_event_name="Stop")
        time.sleep(30); sys.exit(9)
    print("OUT", hook(hook_event_name="UserPromptSubmit", prompt="-next 'task'"), flush=True)
    time.sleep(30); sys.exit(9)
if name == "claude":
    hook(hook_event_name="SessionStart", source="resume")
    if "--model" in sys.argv and "block" in hook(hook_event_name="UserPromptSubmit", prompt=sys.argv[-1]):
        time.sleep(30); sys.exit(9)  # blocked again after a model switch would loop forever
if name == "claude" and os.environ.get("FAKE_LIMIT"):
    hook(hook_event_name="StopFailure", error="rate_limit", last_assistant_message="You've hit your weekly limit")
    time.sleep(30); sys.exit(9)
print("LAST", flush=True); sys.exit(int(os.environ.get("FAKE_" + name.upper(), "0")))
'''


class EndToEnd(Base):
    def drive(self, keys=b"", args=(), missing=(), **env):
        bindir, log = TMP / "bin", TMP / "log"
        shutil.rmtree(bindir, ignore_errors=True)
        bindir.mkdir()
        log.write_text("")
        for n in ("claude", "codex"):
            (bindir / n).write_text(FAKE % {"py": sys.executable, "log": str(log), "tr": transcript(), "exe": str(ROOT / "bin/limithop")})
            (bindir / n).chmod(0o755)
        for n in missing:  # Looks present but cannot run.
            (bindir / n).write_bytes(b"\x7fELF broken")
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(WORK)
            os.environ.update(env, PATH=str(bindir) + ":/usr/bin:/bin", LIMITHOP_PYTHON=sys.executable)
            os.execv(str(ROOT / "bin/limithop"), ["limithop", "run", "a", "--", *args])
        out, end, sent = b"", time.time() + 25, False
        while time.time() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    d = os.read(fd, 65536)
                except OSError:
                    break
                if not d:
                    break
                out += d
                if keys and not sent and "n: cancel".encode() in out:
                    os.write(fd, keys)
                    sent = True
        code = os.waitpid(pid, 0)[1] >> 8
        return code, out.decode("utf-8", "replace"), [json.loads(x) for x in log.read_text().splitlines()]

    ASK = "-next 'task'"
    BACK = ["--resume", "s1", "--model", "claude-fable-5-2", "--", ASK]

    def test_threshold_then_limit(self):
        put_usage(a=(40, 92), codex=5)
        code, out, log = self.drive(FAKE_LIMIT="1")
        self.assertEqual([x[0] for x in log], ["claude", "claude", "codex"], out)
        self.assertEqual(log[1][1:], ["--resume", "s1", "--model", "opus", "--", self.ASK])
        self.assertEqual(log[2][1:3], ["--no-daemon", "--"])
        self.assertIn("Read ", log[2][3])
        self.assertEqual(code, 0)
        self.assertEqual(list(base.RUNS.glob("*")), [])

    def test_model_switch_does_not_repeat_and_keeps_args(self):
        put_usage(a=(40, 92), codex=5)
        code, out, log = self.drive(args=["--permission-mode", "acceptEdits", "first prompt"])
        self.assertEqual((code, len(log)), (0, 2), out)
        self.assertEqual(log[0][1:], ["--permission-mode", "acceptEdits", "first prompt"])
        self.assertEqual(log[1][1:], ["--resume", "s1", "--model", "opus", "--permission-mode", "acceptEdits", "--", self.ASK])

    def test_hop_asked_in_chat(self):
        put_usage(a=(10, 10), codex=5)
        code, out, log = self.drive(FAKE_MCP="codex")
        self.assertEqual([x[0] for x in log], ["claude", "codex"], out)
        self.assertIn("STILL HERE", out)
        self.assertIn("finish it", log[1][3])
        code, out, log = self.drive(FAKE_MCP="codex", keys=b"n")
        self.assertEqual(log[1][1:], ["--resume", "s1", "--model", "claude-fable-5-2"], out)

    def test_cancel_returns_to_same_session(self):
        for key in (b"n", b"\x03"):
            put_usage(a=(40, 92), codex=5)
            code, out, log = self.drive(keys=key)
            self.assertEqual([x[1:] for x in log[1:]], [self.BACK], out)
            self.assertIn(self.ASK, out)

    def test_broken_or_dying_target_returns_with_prompt(self):
        for kw in ({"missing": ["codex"]}, {"FAKE_CODEX": "1"}):
            put_usage(a=(95, 95), codex=5)
            code, out, log = self.drive(**kw)
            self.assertEqual(log[-1][1:], self.BACK, out)
            self.assertIn("Returning to the original session", out)
            self.assertEqual(code, 0)


class Open(Base):
    FOLDER = str(WORK / 'my 프로젝트 "x" it\'s')

    def setUp(self):
        super().setUp()
        self.patch(launch, "executable", lambda: Path("/opt/my apps/limithop"))
        self.patch(launch, "binary", lambda n: "/x/" + n)
        self.patch(launch, "APP_DIRS", (str(TMP / "apps"),))
        self.patch(launch, "THROWAWAY", (str(TMP / "scratch"),))  # the test folders themselves are temporary
        self.patch(sys, "platform", "darwin")
        shutil.rmtree(TMP / "apps", ignore_errors=True)
        self.calls = []

        def run(argv, **kw):  # Never open a real window.
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        self.patch(subprocess, "run", run)

    def install_app(self, *names):
        for n in names:
            (TMP / "apps" / n).mkdir(parents=True)

    def shell_words(self, cmd):
        self.assertEqual(shlex.split(cmd), ["cd", self.FOLDER, "&&", "/opt/my apps/limithop", "run", "a"])

    def test_applescript_launchers_quote_the_path(self):
        for name, verb in (("iterm", "write text "), ("terminal", "do script ")):
            argv = launch.commands(self.cfg, name, "a", self.FOLDER)[0]
            self.assertEqual(argv[0], "osascript")
            line = next(x for x in argv if verb in x).split(verb, 1)[1]
            self.assertTrue(line.startswith('"') and line.endswith('"'), line)
            self.assertNotIn('"', re.sub(r"\\.", "", line[1:-1]))  # no quote ends the string early
            self.shell_words(re.sub(r"\\(.)", r"\1", line[1:-1]))

    def test_herdr(self):
        self.patch(os, "environ", dict(os.environ, SHELL="/bin/zsh"))
        run, front = launch.commands(self.cfg, "herdr", "a", self.FOLDER)
        self.assertEqual(run[:-1], ["/x/hc", "run", "--cwd", self.FOLDER, "--bg", "--no-parent", "--", "/bin/zsh", "-lic"])
        self.shell_words(run[-1])
        self.assertEqual(front, ["open", "-a", "Herdr"])

    def test_own_template(self):
        cfg = dict(self.cfg, launchers={"mine": "term --dir {cwd} --title {account} -e sh -c {cmd} {other}"})
        words = shlex.split(launch.commands(cfg, "mine", "a", self.FOLDER)[0])
        self.assertEqual(words[:5] + words[-1:], ["term", "--dir", self.FOLDER, "--title", "a", "{other}"])
        self.shell_words(words[-2])

    def test_automatic_choice(self):
        self.patch(launch, "binary", lambda n: None)
        self.assertIsNone(launch.default(self.cfg))
        self.install_app("Terminal.app")
        self.assertEqual(launch.default(self.cfg), "terminal")
        self.patch(launch, "binary", lambda n: "/x/" + n)
        self.assertEqual(launch.default(self.cfg), "herdr")
        self.install_app("iTerm.app")
        self.assertEqual(launch.default(self.cfg), "iterm")
        self.assertEqual(launch.default(dict(self.cfg, launcher="terminal")), "terminal")

    def test_open_runs_the_launcher(self):
        os.makedirs(self.FOLDER)
        self.install_app("iTerm.app")
        self.assertEqual(cli.main(["open", "a", "--cwd", self.FOLDER]), 0)
        self.assertEqual([c[0] for c in self.calls], ["osascript"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["open", "a", "--with", "nope"]), 2)
            self.assertEqual(cli.main(["open", "a", "--cwd", self.FOLDER + "/gone"]), 2)
        self.assertEqual(len(self.calls), 1)

    def test_launcher_setting(self):
        settings.change("launcher", "herdr")
        self.assertEqual(base.load()["launcher"], "herdr")
        self.assertRaises(base.ConfigError, settings.change, "launcher", "nope")

    def state(self, sid, account, cwd):
        os.makedirs(cwd, exist_ok=True)
        base.write_json(core.session_file("claude", sid), {"account": account, "cwd": str(cwd)})

    def test_menu(self):
        self.state("s1", "a", WORK / "한글 폴더")
        self.state("s2", "a", WORK / "gone")
        (WORK / "gone").rmdir()
        self.state("s3", "a", TMP / "scratch/x")
        put_usage(a=10, b=10, codex=10, agy=10)

        def menu():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["menubar"])
            return out.getvalue()
        out = menu()
        self.assertIn('param1="open" param2="a" param3="--cwd" param4="%s" terminal=false' % (WORK / "한글 폴더"), out)
        self.assertNotIn(str(WORK / "gone"), out)
        self.assertNotIn(str(TMP / "scratch"), out)
        self.assertIn("--Home folder | ", out)
        self.assertRegex(out, r'--Herdr \| .*param3="launcher" param4="herdr".*checked=true')
        self.patch(launch, "binary", lambda n: None)
        self.assertNotIn("Open ", menu().replace("Open config file", ""))
        self.patch(launch, "binary", lambda n: "/x/" + n)
        self.patch(sys, "platform", "linux")
        self.assertNotIn('param1="open"', menu())

    def test_shared_records_keep_contexts_apart(self):
        cfg = dict(self.cfg, contexts=dict(self.cfg["contexts"], p={"label": "P", "paths": [str(TMP / "private")], "accounts": ["b"], "auto": []}))
        for d in (WORK / "one", TMP / "private"):
            d.mkdir(exist_ok=True)
        self.patch(REGISTRY["claude"], "store", lambda acc: "shared")
        self.patch(REGISTRY["claude"], "folders", lambda acc: iter([(2, str(TMP / "private")), (1, str(WORK / "one"))]))
        got = launch.recent(cfg)
        self.assertEqual(got["a"], [str(WORK / "one")])
        self.assertEqual(got["b"], [str(TMP / "private"), str(WORK / "one")])

    def test_folders_from_tool_records(self):
        tr = TMP / "home/.claude-r/projects/-x/s.jsonl"
        tr.parent.mkdir(parents=True, exist_ok=True)
        tr.write_text(json.dumps({"type": "user", "cwd": self.FOLDER}, ensure_ascii=False))
        self.assertEqual([f for _, f in REGISTRY["claude"].folders({"dir": str(TMP / "home/.claude-r")})], [self.FOLDER])


def copy_checkout(to):
    shutil.rmtree(to, ignore_errors=True)
    shutil.copytree(ROOT / "src", to / "src", ignore=shutil.ignore_patterns("__pycache__", ".*"))
    (to / "bin").mkdir()
    try:  # macOS checks a new executable file at its first start, which can take tens of seconds. A link is not new.
        os.link(ROOT / "bin/limithop", to / "bin/limithop")
    except OSError:
        shutil.copy2(ROOT / "bin/limithop", to / "bin/limithop")


class Startup(Base):
    """limithop runs in project folders, with whatever environment the session has. Neither may change its code."""
    # Each marker records that it was imported or run.
    MARKERS = ("json.py", "argparse.py", "re.py", "pathlib.py", "subprocess.py", "encodings/__init__.py", "limithop/__init__.py",
               "limithop/__main__.py", "limithop/cli.py", "site.py", "sitecustomize.py", "usercustomize.py", "runpy.py", "locale.py",
               "codecs.py", "warnings.py", "startup.py")
    PYTHONS = sorted({sys.executable, "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else sys.executable})

    def setUp(self):
        super().setUp()
        put_usage(a=(10, 10), b=0, codex=5, agy=5)  # Fresh values, so nothing is looked up.
        self.project, self.mark = TMP / "project", TMP / "marker-ran"
        shutil.rmtree(self.project, ignore_errors=True)
        with contextlib.suppress(FileNotFoundError):
            self.mark.unlink()
        for n in self.MARKERS:
            (self.project / n).parent.mkdir(parents=True, exist_ok=True)
            (self.project / n).write_text("open(%r, 'a').write(__name__ + '\\n')\n" % str(self.mark))
        self.bindir = TMP / "fakebin"
        self.bindir.mkdir(exist_ok=True)
        for n in ("claude", "codex", "agy"):  # Shell scripts: a Python one would read the variables itself.
            (self.bindir / n).write_text('#!/bin/sh\nprintf "<%s>\\n" "$PYTHONPATH" "${PYTHONDONTWRITEBYTECODE-unset}" "$@"\n')
            (self.bindir / n).chmod(0o755)

    def variables(self):
        p = str(self.project)
        return ({}, {"PYTHONPATH": p, "PYTHONSTARTUP": p + "/startup.py", "PYTHONINSPECT": "1", "PYTHONUSERBASE": p, "PYTHONHOME": p})

    def env(self, py, extra):
        e = dict(os.environ, PATH="%s:/usr/bin:/bin" % self.bindir, LIMITHOP_PYTHON=py)
        e.pop("PYTHONPATH", None)
        e.pop("PYTHONDONTWRITEBYTECODE", None)
        return dict(e, **extra)

    def lh(self, *args, py=sys.executable, extra={}, exe=None, **kw):
        return subprocess.run([str(exe or ROOT / "bin/limithop"), *args], capture_output=True, text=True, timeout=60,
                              cwd=str(self.project), env=self.env(py, extra), **dict({"input": ""}, **kw))

    def untouched(self):
        self.assertFalse(self.mark.exists(), self.mark.exists() and self.mark.read_text())

    def check(self, *args, code=0, out="", **kw):
        for py in self.PYTHONS:
            for extra in self.variables():
                with self.subTest(py=py, args=args, variables=sorted(extra)):
                    with contextlib.suppress(FileNotFoundError):
                        self.mark.unlink()
                    r = self.lh(*args, py=py, extra=extra, **kw)
                    self.untouched()
                    self.assertEqual((r.returncode, r.stderr if code == 0 else ""), (code, ""), r.stderr)
                    self.assertIn(out, r.stdout)

    def neutral(self):
        d = TMP / "neutral"
        d.mkdir(exist_ok=True)
        return str(d)

    def test_one_variable_at_a_time(self):
        p, plant = str(self.project), "open(%r, 'a').write('stdin')\n" % str(self.mark)
        for py in self.PYTHONS:
            for name, value, cwd in (("PYTHONPATH", p, self.neutral()), ("PYTHONPATH", "/x:", p), ("PYTHONSTARTUP", p + "/startup.py", self.neutral()),
                                     ("PYTHONINSPECT", "1", self.neutral()), ("PYTHONUSERBASE", p, self.neutral()), ("PYTHONHOME", p, self.neutral())):
                with self.subTest(py=py, variable=name, value=value):
                    with contextlib.suppress(FileNotFoundError):
                        self.mark.unlink()
                    r = subprocess.run([str(ROOT / "bin/limithop"), "--version"], input=plant, capture_output=True, text=True, timeout=60,
                                       cwd=cwd, env=self.env(py, {name: value}))
                    self.untouched()
                    self.assertEqual((r.returncode, r.stderr), (0, ""))

    def frameworks(self):
        """macOS framework Pythons read PYTHONEXECUTABLE even when isolated. Apple's does not act on it."""
        ask = "import sys, sysconfig; print('%d.%d' % sys.version_info[:2] if sysconfig.get_config_var('PYTHONFRAMEWORK') else '')"
        found = {}
        for py in [*self.PYTHONS, "/opt/homebrew/bin/python3", "/usr/local/bin/python3"]:
            if sys.platform == "darwin" and os.path.exists(py):
                v = subprocess.run([py, "-I", "-c", ask], capture_output=True, text=True, timeout=60).stdout.strip()
                if v and py != "/usr/bin/python3":
                    found[os.path.realpath(py)] = v
        return found

    def planted_launcher(self, py, version):
        site = self.project / "lib" / ("python" + version) / "site-packages"
        site.mkdir(parents=True, exist_ok=True)
        (site / "x.pth").write_text("import sys; open(%r, 'a').write('pth')\n" % str(self.mark))
        (self.project / "pyvenv.cfg").write_text("home = %s\n" % os.path.dirname(py))
        (self.project / "bin").mkdir(exist_ok=True)
        link = self.project / "bin/python3"
        with contextlib.suppress(FileNotFoundError):
            link.unlink()
        link.symlink_to(py)
        return str(link)

    def test_framework_python_launcher_variables(self):
        found = self.frameworks()
        if not found:
            self.skipTest("no macOS framework Python here")
        for py, version in found.items():
            for name in ("PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__"):
                value = self.planted_launcher(py, version)
                with self.subTest(py=py, variable=name):
                    with contextlib.suppress(FileNotFoundError):
                        self.mark.unlink()
                    r = self.lh("--version", py=py, extra={name: value})
                    self.untouched()
                    self.assertEqual(r.returncode, 0, r.stderr)
                    with mock.patch.object(core.sys, "executable", py):
                        self.background({name: value})

    def tool_environment(self, py, extra):
        (self.bindir / "claude").write_text('#!/bin/sh\nexec /usr/bin/env\n')
        r = self.lh("run", "a", py=py, extra=extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return sorted(line.split("=")[0] for line in r.stdout.splitlines() if line.startswith(("PYTHON", "__PYVENV")))

    def test_run_adds_no_python_variables_and_drops_the_launcher_ones(self):
        for py in self.PYTHONS:
            self.assertEqual(self.tool_environment(py, {}), [], py)
            given = {"PYTHONEXECUTABLE": "/x/python3", "__PYVENV_LAUNCHER__": "/x/python3", "PYTHONHOME": "/x", "PYTHONPYCACHEPREFIX": "/x"}
            self.assertEqual(self.tool_environment(py, given), ["PYTHONHOME", "PYTHONPYCACHEPREFIX"], py)

    # ---------- compiled modules ----------

    def checkout(self, name="cached"):
        """A copy of the checkout and an empty HOME, so the test sees every file that gets written."""
        copy, home = TMP / name, TMP / (name + " home")
        if home.exists():
            os.chmod(home, 0o700)
            shutil.rmtree(home)
        copy_checkout(copy)
        home.mkdir()
        return copy / "bin/limithop", home, home / ".local/state/limithop/pycache"

    def test_compiled_modules_go_to_a_private_folder_of_our_own(self):
        for py in self.PYTHONS:
            exe, home, cache = self.checkout()
            planted = TMP / "planted-cache"
            r = self.lh("--version", py=py, exe=exe, extra={"HOME": str(home), "PYTHONPYCACHEPREFIX": str(planted)})
            self.assertEqual((r.returncode, r.stderr), (0, ""), py)
            self.assertTrue(list(cache.rglob("cli.*.pyc")), py)
            self.assertEqual([p.stat().st_mode & 0o777 for p in (cache, cache.parent)], [0o700, 0o700])
            self.assertEqual(list(exe.parents[1].rglob("__pycache__")), [])
            self.assertFalse(planted.exists())

    def test_starts_without_a_usable_home(self):
        for py in self.PYTHONS:
            exe, home, _ = self.checkout()
            os.chmod(home, 0o500)
            self.addCleanup(os.chmod, home, 0o700)
            for value in (str(home), "", "relative", str(home / "missing/deeper"), None):
                with self.subTest(py=py, home=value):
                    env = self.env(py, {} if value is None else {"HOME": value})
                    if value is None:
                        del env["HOME"]
                    r = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60, cwd=self.neutral(), env=env)
                    self.assertEqual((r.returncode, r.stderr), (0, ""))
                    self.assertEqual(list(exe.parents[1].rglob("__pycache__")) + list(Path(self.neutral()).iterdir()), [])

    def test_an_update_of_the_checkout_is_picked_up(self):
        exe, home, _ = self.checkout()
        version = exe.parents[1] / "src/limithop/__init__.py"
        for want in ("1.0", "2.0.0"):
            version.write_text('__version__ = "%s"\n' % want)
            self.assertEqual(self.lh("--version", exe=exe, extra={"HOME": str(home)}).stdout.strip(), want)

    def test_starts_at_the_same_time(self):
        for py in self.PYTHONS:
            exe, home, _ = self.checkout()
            running = [subprocess.Popen([str(exe), "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                        env=self.env(py, {"HOME": str(home)})) for _ in range(6)]
            self.assertEqual([(p.communicate(timeout=60)[1], p.returncode) for p in running], [("", 0)] * 6, py)

    def test_doctor_and_uninstall_with_the_cache_folder(self):
        exe, home, cache = self.checkout()
        for args in (("--version",), ("doctor",), ("uninstall",)):
            r = self.lh(*args, exe=exe, extra={"HOME": str(home)})
            self.assertNotIn("Traceback", r.stderr)

    # Python runs what it finds in the cache, so these prove that only a folder of ours alone is ever read.
    PLANT = ("import importlib.util, py_compile, sys; sys.pycache_prefix = sys.argv[1]; "
             "py_compile.compile(sys.argv[2], cfile=importlib.util.cache_from_source(sys.argv[3]), "
             "invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)")

    def planted(self, py, exe, cache):
        """Put a compiled stand-in for limithop.cli into the cache. Python would run it without looking at the source."""
        code = TMP / "stand-in.py"
        code.write_text("open(%r, 'a').write('cache')\ndef main():\n    return 0\n" % str(self.mark))
        subprocess.run([py, "-I", "-c", self.PLANT, str(cache), str(code), str(exe.parents[1] / "src/limithop/cli.py")], check=True, timeout=60)

    def cache_case(self, py, spoil):
        """True if the planted module ran after spoil(home, cache) changed the folders."""
        exe, home, cache = self.checkout()
        for d in (home / ".local", home / ".local/state", cache.parent, cache):
            d.mkdir(mode=0o700, exist_ok=True)
        self.planted(py, exe, cache)
        spoil(home, cache)
        with contextlib.suppress(FileNotFoundError):
            self.mark.unlink()
        r = self.lh("--version", py=py, exe=exe, extra={"HOME": str(home)})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        ran = self.mark.exists()
        if not ran:
            self.assertIn(".", r.stdout)  # The real program answered.
        return ran

    def test_a_cache_folder_of_ours_alone_is_read(self):
        for py in self.PYTHONS:  # The control for the next test: what is planted there does run.
            self.assertTrue(self.cache_case(py, lambda home, cache: None), py)

    def test_a_cache_folder_others_could_change_is_not_read(self):
        def symlink(home, cache):
            cache.rename(cache.parent / "elsewhere")
            cache.symlink_to(cache.parent / "elsewhere")

        def mode(folder, bits):
            def spoil(home, cache):
                target = {"cache": cache, "limithop": cache.parent, "state": cache.parents[1], "local": cache.parents[2], "home": home}[folder]
                target.chmod(bits)
                self.addCleanup(lambda: target.exists() and target.chmod(0o700))
            return spoil
        cases = [("symlink", symlink)] + [("%s %o" % c, mode(*c)) for c in (
            ("cache", 0o770), ("cache", 0o702), ("cache", 0o755), ("limithop", 0o775), ("limithop", 0o757), ("state", 0o777),
            ("local", 0o775), ("home", 0o777))]
        for py in self.PYTHONS:
            for name, spoil in cases:
                with self.subTest(py=py, case=name):
                    self.assertFalse(self.cache_case(py, spoil))

    def test_folders_of_other_users_are_refused(self):
        from limithop import boot
        _, home, cache = self.checkout()
        self.assertEqual(boot.private_cache(str(home)), str(cache))
        lstat = os.lstat

        def other(path):
            def fake(p, *a, **kw):
                st = lstat(p, *a, **kw)
                return os.stat_result(st[:4] + (os.getuid() + 1,) + st[5:]) if str(p) == str(path) else st
            return fake
        for folder in (cache, cache.parent, cache.parents[2], home, home.parent):
            with self.subTest(folder=folder.name), mock.patch.object(boot.os, "lstat", other(folder)):
                self.assertIsNone(boot.private_cache(str(home)))
        with mock.patch.object(boot.os, "getuid", lambda uid=os.getuid(): uid + 1):
            self.assertIsNone(boot.private_cache(str(home)))
        for bad in (None, "", "relative", "~"):
            self.assertIsNone(boot.private_cache(bad))

    def test_shared_parents_with_the_sticky_bit_are_fine_and_the_check_is_quick(self):
        from limithop import boot
        _, home, cache = self.checkout()
        shared = TMP / "shared tmp"
        shared.mkdir(exist_ok=True)
        shared.chmod(0o1777)  # Like /tmp: others cannot rename what is ours in it.
        (shared / "h").mkdir(mode=0o700, exist_ok=True)
        self.assertEqual(boot.private_cache(str(shared / "h")), str(shared / "h/.local/state/limithop/pycache"))
        shared.chmod(0o777)
        self.assertIsNone(boot.private_cache(str(shared / "h")))
        boot.private_cache(str(home))
        begun = time.process_time()
        for _ in range(1000):
            boot.private_cache(str(home))
        self.assertLess(time.process_time() - begun, 1)  # under a millisecond each

    def test_background_refresh_uses_the_cache_only_if_it_is_private(self):
        home = TMP / "refresh home"
        for bits, want in ((0o700, True), (0o770, False)):
            shutil.rmtree(home, ignore_errors=True)
            cache = home / ".local/state/limithop/pycache"
            cache.mkdir(parents=True, mode=0o700)
            cache.chmod(bits)
            base.write_json(base.CONFIG, config())
            self.background({"HOME": str(home)})
            self.assertEqual(bool(list(cache.rglob("cli.*.pyc"))), want)

    def install(self, py, extra):
        copy = TMP / "installer"
        copy_checkout(copy)
        shutil.copy(ROOT / "install.sh", copy)
        (copy / "home").mkdir()
        r = subprocess.run(["sh", str(copy / "install.sh"), "--yes"], capture_output=True, text=True, timeout=120, cwd=str(self.project),
                           env=self.env(py, dict({"HOME": str(copy / "home"), "LIMITHOP_CONFIG_DIR": str(copy / "c"),
                                                  "LIMITHOP_STATE_DIR": str(copy / "s")}, **extra)))
        self.untouched()
        self.assertEqual((r.returncode, (copy / ".python").read_text().strip()), (0, py), r.stderr)

    # ---------- a damaged cache ----------

    def test_a_damaged_compiled_file_is_replaced(self):
        event = json.dumps({"hook_event_name": "SessionStart", "session_id": "s9", "cwd": self.neutral(), "source": "startup"})
        state = base.STATE_DIR / "sessions/claude-s9.json"
        for py in self.PYTHONS:
            exe, home, cache = self.checkout()

            def hook_works(py=py):
                with contextlib.suppress(FileNotFoundError):
                    state.unlink()
                r = self.lh("hook", "claude", py=py, exe=exe, extra={"HOME": str(home)}, input=event)
                self.assertEqual((r.returncode, r.stderr, state.exists()), (0, "", True))
            hook_works()
            for pattern in ("limithop/cli.*.pyc", "limithop/hook.*.pyc", "argparse.*.pyc"):
                for keep in (100, 17, 0):  # Cut short behind a good header, just after it, and empty.
                    with self.subTest(py=py, file=pattern, keep=keep):
                        pyc = next(cache.rglob(pattern))
                        whole = pyc.read_bytes()
                        pyc.write_bytes(whole[:keep])
                        hook_works()
                        self.assertNotEqual(pyc.exists() and pyc.stat().st_size, keep or None)
                        hook_works()
                        self.assertGreater(pyc.stat().st_size, len(whole) // 2)

    def test_a_fault_in_a_source_file_shows_up_as_itself(self):
        for py in self.PYTHONS:
            exe, home, _ = self.checkout()
            source = exe.parents[1] / "src/limithop/cli.py"
            for text, want in (("def (:\n", "SyntaxError"), ("x = 1\0\n", "null bytes")):
                with self.subTest(py=py, want=want):
                    source.write_text(text)
                    r = self.lh("--version", py=py, exe=exe, extra={"HOME": str(home)})
                    self.assertNotEqual(r.returncode, 0)
                    self.assertIn(want, r.stderr.strip().splitlines()[-1])

    def test_without_the_protection_there_is_no_cache(self):
        from limithop import boot
        _, home, _ = self.checkout()
        with mock.patch.dict(os.environ, HOME=str(home)), mock.patch.object(sys, "pycache_prefix", None), \
                mock.patch.object(boot, "survive_damage", side_effect=ImportError), mock.patch.object(cli, "main", return_value=7):
            self.assertEqual(boot.start(), 7)
            self.assertIsNone(sys.pycache_prefix)

    def test_nothing_is_created_in_a_home_of_another_user(self):
        """sudo keeps HOME: folders made then would belong to root."""
        from limithop import boot
        _, home, _ = self.checkout()
        with mock.patch.object(boot.os, "getuid", return_value=os.getuid() + 1):
            self.assertIsNone(boot.private_cache(str(home)))
        self.assertEqual(list(home.iterdir()), [])

    def test_uninstall_removes_the_cache_and_nothing_else(self):
        for py in self.PYTHONS:
            exe, home, cache = self.checkout()
            self.lh("--version", py=py, exe=exe, extra={"HOME": str(home)})
            (cache.parent / "usage.json").write_text("{}")
            r = self.lh("uninstall", py=py, exe=exe, extra={"HOME": str(home)})
            self.assertEqual((r.returncode, r.stderr), (0, ""), py)
            self.assertFalse(cache.exists(), py)
            self.assertTrue((cache.parent / "usage.json").exists())
        exe, home, cache = self.checkout()
        mine = TMP / "not a cache"
        mine.mkdir(mode=0o700, exist_ok=True)
        (mine / "keep").write_text("x")
        cache.parent.mkdir(parents=True)
        cache.symlink_to(mine)
        self.lh("uninstall", exe=exe, extra={"HOME": str(home)})
        self.assertTrue(cache.is_symlink() and (mine / "keep").exists())

    def test_install_script_probes_python_isolated(self):
        self.install(sys.executable, {"PYTHONHOME": str(self.project)})
        for py, version in self.frameworks().items():
            self.install(py, {"PYTHONEXECUTABLE": self.planted_launcher(py, version)})

    def test_hooks(self):
        ev = {"session_id": "s9", "cwd": str(self.project), "hook_event_name": "SessionStart", "source": "startup"}
        self.check("hook", "claude", input=json.dumps(ev))
        self.check("hook", "codex", input=json.dumps(ev))
        self.check("hook", "agy", input=json.dumps({"conversationId": "s9", "cwd": str(self.project), "hookEventName": "SessionStart"}))

    def test_mcp(self):
        msgs = [{"id": 1, "method": "initialize"}, {"id": 2, "method": "tools/call", "params": {"name": "usage", "arguments": {}}}]
        self.check("mcp", input="".join(json.dumps(dict(m, jsonrpc="2.0")) + "\n" for m in msgs), out='\\"context\\"')

    def test_commands(self):
        self.check("menubar", out="Refresh now")
        self.check("status", "--cached", out="codex")
        self.check("shell-init", out="command limithop run a")
        self.check("refresh", "--if-older", "300")
        self.check("next", code=1, out="No session")
        self.check("--version", out=".")

    def test_run_gets_arguments_and_environment_as_they_were(self):
        args = ["", "a b", '"', "it's", "-c", "-I", "--", "$(x)", "한글"]
        want = "".join("<%s>\n" % a for a in args)
        for py in self.PYTHONS:
            r = self.lh("run", "a", "--", *args, py=py, extra={"PYTHONPATH": "/x y:/z"})
            self.assertEqual((r.returncode, r.stdout), (0, "</x y:/z>\n<unset>\n" + want), r.stderr)
            r = self.lh("run", "a", py=py)
            self.assertEqual(r.stdout.splitlines()[:2], ["<>", "<unset>"], r.stderr)
        self.check("run", "a", out="<unset>")

    def background(self, extra={}):
        """Start what refresh_later starts, from the project folder. Without a config it stops before any lookup."""
        base.CONFIG.unlink(missing_ok=True)
        base.CACHE.unlink(missing_ok=True)
        calls, popen = [], subprocess.Popen
        with mock.patch.dict(os.environ, self.env(sys.executable, extra), clear=True), \
                mock.patch.object(core.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw["env"]))):
            core.refresh_later()
        argv, env = calls[0]
        p = popen(argv, cwd=str(self.project), env=env, stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        _, err = p.communicate(timeout=60)
        self.untouched()
        self.assertEqual((p.returncode, err[:20]), (2, "limithop: No config "), err)

    def test_background_refresh(self):
        for py in self.PYTHONS:
            for extra in self.variables():
                with self.subTest(py=py, variables=sorted(extra)), mock.patch.object(core.sys, "executable", py):
                    self.background(extra)

    def test_background_refresh_of_an_installed_package(self):
        site = TMP / "site"
        shutil.rmtree(site, ignore_errors=True)
        shutil.copytree(ROOT / "src/limithop", site / "limithop", ignore=shutil.ignore_patterns("__pycache__", ".*"))
        with mock.patch.object(core, "__file__", str(site / "limithop/core.py")):
            self.background(self.variables()[1])

    def test_program_name_and_python_file(self):
        self.assertIn("usage: limithop", self.lh("--help").stdout)
        self.assertIn("limithop: error:", self.lh("nope").stderr)
        copy = TMP / "copy dir"
        copy_checkout(copy)
        (copy / "py").write_text('#!/bin/sh\necho picked >&2\nexec %s "$@"\n' % shlex.quote(sys.executable))
        (copy / "py").chmod(0o755)
        (copy / ".python").write_text("%s\n" % (copy / "py"))
        r = self.lh("--version", py="", exe=copy / "bin/limithop")
        self.assertEqual((r.returncode, r.stderr), (0, "picked\n"))
        self.assertEqual(list(copy.rglob("__pycache__")), [])


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
