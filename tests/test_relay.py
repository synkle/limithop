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
import signal
import subprocess
import sys
import tempfile
import termios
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
from limithop import run as supervisor  # noqa: E402
from limithop import shellrc  # noqa: E402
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


def fresh_executable(path, text):
    """Write a script and run it once before any clock starts: macOS checks a new executable at its first run,
    which can take tens of seconds. That run stops at the added first lines.
    """
    first, rest = text.split("\n", 1)
    stop = 'import sys\nif sys.argv[1:] == ["--warm"]: sys.exit()' if "python" in first else '[ "$1" = --warm ] && exit'
    path.write_text("\n".join((first, stop, rest)))
    path.chmod(0o755)
    subprocess.run([str(path), "--warm"], check=True, capture_output=True, timeout=300)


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

    def next_says(self, model, accounts=("a",), **usage):
        """What `limithop next` prints for a session of account a on this model when it has nothing to offer."""
        base.write_json(base.CONFIG, config(accounts={n: config()["accounts"][n] for n in accounts}, contexts={}))
        put_usage(**usage)
        session = {"tool": "claude", "sid": "s1", "transcript": transcript(), "last": "x", "model": model,
                   "at": time.time(), "account": "a", "blocked": False}
        self.patch(core, "sessions_for", lambda *a: [session])
        self.patch(core, "refresh", lambda *a: {})
        self.patch(cli, "_pick", lambda *a: 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["next"]), 1)
        return out.getvalue()

    def test_next_says_when_there_is_nowhere_else_to_go(self):
        said = self.next_says("claude-opus-5", a=5)
        self.assertIn("There is no other model or tool to continue with here.", said)
        self.assertNotIn("Nothing has room", said)

    def test_next_says_nothing_has_room_only_when_something_is_full(self):
        self.assertIn("Nothing has room", self.next_says("claude-opus-5", a=99))
        self.assertIn("Nothing has room", self.next_says("claude-opus-5", ("a", "codex"), a=5, codex=99))

    def test_next_says_when_usage_is_unknown(self):
        for accounts, usage in ((("a",), {}), (("a", "codex"), {"a": 5})):
            said = self.next_says("claude-opus-5", accounts, **usage)
            self.assertIn("Could not look up usage for %s" % accounts[-1], said)
            self.assertNotIn("Nothing has room", said)
            self.assertNotIn("no other model", said)

    def test_next_says_why_a_tool_cannot_take_over(self):
        self.not_ready.add("codex")
        self.assertIn("missing", self.next_says("claude-opus-5", ("a", "codex"), a=5, codex=5))

    def test_handing_over_names_the_company(self):
        put_usage(a=(5, 5), codex=5)
        label = "Hand over to codex (sends your work to OpenAI)"
        self.assertIn(label, [o["label"] for o in core.manual_options(self.cfg, "w", "a")])
        self.assertIn(label, [o["label"] for o in core.stops(self.cfg, "w", "a", "", {"claude": "a"})])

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

    def codex_line(self):
        self.patch(core, "refresh", lambda *a: {})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["doctor"])
        return next(l for l in out.getvalue().splitlines() if "Codex hooks" in l)

    def test_doctor_knows_that_codex_hooks_have_not_run_since_they_were_written(self):
        hooks = TMP / "home/.codex/hooks.json"
        shutil.rmtree(hooks.parent, ignore_errors=True)
        hooks.parent.mkdir(parents=True)
        install.apply(self.cfg, True)
        self.assertIn("never ran yet", self.codex_line())
        self.assertIn("then send a prompt there", self.codex_line())  # Trusting alone leaves this line as it is.
        state = core.session_file("codex", "old")
        base.write_json(state, {"tool": "codex", "account": "codex"})
        written = hooks.stat().st_mtime
        os.utime(state, (written - 60, written - 60))
        self.assertIn("trust them again in /hooks, then send a prompt there", self.codex_line())
        os.utime(state, (written + 60, written + 60))
        self.assertIn("have run", self.codex_line())
        base.write_json(state, {"tool": "codex", "account": "gone"})  # Another profile's session proves nothing here.
        os.utime(state, (written + 60, written + 60))
        self.assertIn("trust them again in /hooks, then send a prompt there", self.codex_line())

    def test_doctor_does_not_count_a_session_still_running_the_former_command(self):
        hooks = TMP / "home/.codex/hooks.json"
        shutil.rmtree(hooks.parent, ignore_errors=True)
        hooks.parent.mkdir(parents=True)
        install.apply(self.cfg, True)
        state = core.session_file("codex", "open")
        for form, want in (("script", "trust them again"), (install.command("codex"), "have run"), (None, "have run")):
            base.write_json(state, dict({"account": "codex"}, **({"form": form} if form else {})))
            os.utime(state, (hooks.stat().st_mtime + 60,) * 2)
            self.assertIn(want, self.codex_line(), form)

    def test_the_codex_hook_records_how_it_was_started(self):
        event = json.dumps({"hook_event_name": "SessionStart", "session_id": "form", "cwd": str(WORK), "source": "startup"})
        r = subprocess.run([str(ROOT / "bin/limithop"), "hook", "codex"], input=event, capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, LIMITHOP_PYTHON=sys.executable))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(base.read_json(core.session_file("codex", "form"))["form"], install.command("codex"))

    def test_broken_settings_file_does_not_crash_doctor(self):
        s = TMP / "home/.claude/settings.json"
        s.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(s.unlink)
        for raw in (b"{broken", b"\xff\xfe", b"[1]", b'{"hooks": [1]}'):
            s.write_bytes(raw)
            self.assertFalse(install.installed(self.cfg)[str(s)], raw)
            for on in (True, False):
                install.apply(self.cfg, on)
                self.assertEqual(s.read_bytes(), raw)

    def test_odd_hook_entries_are_left_alone(self):
        odd = {"hooks": {"Stop": ["text", 3, {"hooks": "x"}, {"hooks": [None, {"command": None}]}], "SessionStart": {"a": 1}, "Other": None}}
        added = install.add("claude", odd)
        self.assertEqual(added["hooks"]["Stop"][:4], odd["hooks"]["Stop"])
        self.assertEqual((added["hooks"]["SessionStart"], added["hooks"]["Other"]), ({"a": 1}, None))
        self.assertEqual(install.strip("claude", added), odd)


    def test_only_our_own_hook_forms_are_removed(self):
        boot = "'import sys; from limithop.boot import start; sys.exit(start())'"
        folder = shlex.quote(core.CODE) + " '/my lib'"
        env = "/usr/bin/env -u PYTHONEXECUTABLE -u __PYVENV_LAUNCHER__ "
        ours = ['"/Users/a b/.local/bin/limithop" hook claude', '"/x/venv/bin/limithop" hook agy', '"/x/limithop/bin/limithop" hook codex',
                "/x/python -I -B -X utf8 -c %s hook claude" % boot, env + "'/x y/python' -I -B -X utf8 -c %s hook codex" % boot,
                "/x/python -I -B -X utf8 -c %s hook agy" % folder]
        others = ["/x/limithop-tools/notify.sh hook claude", '"/x/limithop-tools/notify.sh" hook claude', "notify --tag limithop hook me",
                  '"/x/bin/limithop" hook claude; say done', '"/x/bin/mylimithop" hook claude', "python -c 'from limithop.boot import x' hook claude"]
        for command in ours:
            self.assertTrue(install._ours({"command": command}), command)
        for command in others:
            self.assertFalse(install._ours({"command": command}), command)

    def test_a_checkout_registers_only_its_own_link(self):
        home = TMP / "link home"
        shutil.rmtree(home, ignore_errors=True)
        link = home / ".local/bin/limithop"
        link.parent.mkdir(parents=True)
        self.patch(install, "HOME", home)
        own = ROOT / "bin/limithop"
        self.assertEqual(install.executable(), own)
        link.write_text("another install")
        self.assertEqual(install.executable(), own)
        link.unlink()
        link.symlink_to(own)
        self.assertEqual(install.executable(), link)

    def test_an_empty_list_of_hooks_is_not_reported_as_unchanged(self):
        s = TMP / "home/.claude/settings.json"
        s.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(s.unlink)
        s.write_text('{"hooks": []}')
        line = next(l for l in install.apply(self.cfg, True) if str(s) in l)
        self.assertIn("unexpected format", line)
        self.assertEqual(s.read_text(), '{"hooks": []}')

class Setup(Base):
    """limithop init, uninstall and doctor in an empty temporary HOME, with answers typed for the user."""
    HOME = TMP / "setup home"
    OLD, DOCUMENTED = 'eval "$(limithop shell-init)"', 'eval "$(PYTHONPATH= limithop shell-init)"'

    def setUp(self):
        super().setUp()
        base.CONFIG.unlink()
        shutil.rmtree(self.HOME, ignore_errors=True)
        (self.HOME / "code").mkdir(parents=True)
        zsh = shutil.which("zsh")
        if not zsh:  # The files are only syntax checked, and bash does for what is written here.
            zsh = str(TMP / "zsh")
            if not os.path.exists(zsh):
                os.symlink(shutil.which("bash"), zsh)
        env = mock.patch.dict(os.environ, HOME=str(self.HOME), SHELL=zsh, PATH="/usr/bin:/bin")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ZDOTDIR", None)
        for module in (base, install, shellrc):
            self.patch(module, "HOME", self.HOME)
        self.patch(core, "refresh", lambda *a: {})
        self.tools = ["claude"]
        self.patch(cli, "binary", lambda t: "/x/" + t if t in self.tools else None)
        self.rc = self.HOME / ".zshrc"
        self.command = shlex.quote(str(ROOT / "bin/limithop"))
        self.line = self.guarded(self.command)

    @staticmethod
    def guarded(command):
        return 'if [ -x %s ]; then eval "$(PYTHONPATH= %s shell-init)"; fi' % (command, command)

    def limithop(self, *args, answers=()):
        """Returns (output, questions). A question past the last answer gets the end of input, as without a terminal."""
        asked, left = [], list(answers)

        def answer(question=""):
            asked.append(question)
            if not left:
                raise EOFError
            return left.pop(0)
        with mock.patch("builtins.input", answer), contextlib.redirect_stdout(io.StringIO()) as out:
            self.code = cli.main(list(args))
        self.assertEqual(left, [], out.getvalue())
        return out.getvalue(), asked

    def init(self, *answers, args=()):
        return self.limithop("init", *args, answers=answers)

    def settings(self):
        return base.read_json(base.CONFIG)

    def files(self):
        return {str(p.relative_to(self.HOME)): p.read_bytes() for p in sorted(self.HOME.rglob("*")) if p.is_file()}

    def hooked(self, tool="claude"):
        path = self.HOME / {"claude": ".claude/settings.json", "codex": ".codex/hooks.json"}[tool]
        return path.exists() and "limithop" in path.read_text()

    def test_claude_alone_takes_one_answer(self):
        out, asked = self.init("")
        self.assertEqual(len(asked), 1)
        self.assertTrue(self.hooked())
        self.assertEqual(self.rc.read_text(), self.line + "\n")
        self.assertIn(str(self.HOME / ".claude/settings.json"), out)
        self.assertIn(str(self.rc), out)
        self.assertIn(self.line, out)
        self.assertEqual(out.strip().splitlines()[-1], "Next: open a new terminal and run claude")
        self.assertNotIn("type /hooks", out)
        self.assertIn("      %s\n" % self.line, out)  # On a line of its own.
        self.assertNotIn("Config written", out)
        self.assertNotIn("mcp", out)
        self.assertIn(str(base.CONFIG), out)
        self.assertEqual(self.settings()["contexts"], {})

    def test_another_tool_is_off_unless_named(self):
        self.tools = ["claude", "codex", "agy"]
        for answer in ("", "n", "none"):
            base.CONFIG.unlink(missing_ok=True)
            out, asked = self.init(answer, "")
            self.assertEqual(len(asked), 2)  # One question for all tools, then the confirmation.
            self.assertIn("claude (Anthropic), codex (OpenAI), agy (Google)", asked[0])
            self.assertIn("read the full transcript", asked[0])
            self.assertIn("(names, all, Enter for none)", asked[0])
            self.assertEqual(self.settings()["contexts"], {})

    def test_one_tool_is_not_asked_about(self):
        for tool in ("claude", "codex", "agy"):
            base.CONFIG.unlink(missing_ok=True)
            self.tools = [tool]
            self.assertEqual([q for q in self.init("n")[1] if "another tool" in q], [])

    def test_the_first_tool_can_take_over_too(self):
        self.tools = ["claude", "codex"]
        out, asked = self.init("Claude", "~/code", "")
        self.assertEqual(len(asked), 3)
        self.assertEqual(self.settings()["contexts"]["projects"]["auto"], ["model", "claude"])
        cfg = base.load()
        put_usage(claude=5, codex=95)  # From a codex session the hop goes to claude, and codex never to itself.
        self.assertEqual([o["account"] for o in core.stops(cfg, "projects", "codex", "", {"codex": "codex"})], ["claude"])

    def test_names_all_and_the_order_given(self):
        self.tools = ["claude", "codex", "agy"]
        for answer, want in (("all", ["claude", "codex", "agy"]), ("agy, codex", ["agy", "codex"]), ("codex codex", ["codex"])):
            with self.subTest(answer=answer):
                base.CONFIG.unlink(missing_ok=True)
                self.init(answer, "~/code", "")
                self.assertEqual(self.settings()["contexts"]["projects"]["auto"], ["model", *want])

    def two_claude_accounts(self, first, second):
        claude = {"tool": "claude"}
        base.write_json(base.CONFIG, config(accounts={first: claude, second: claude, "codex": {"tool": "codex"}}, contexts={}))

    def auto(self):
        return self.settings()["contexts"]["projects"]["auto"]

    def test_an_account_is_taken_exactly_as_typed(self):
        for order in (("work", "claude"), ("claude", "work")):
            for typed in ("claude", "work"):
                with self.subTest(order=order, typed=typed):
                    self.two_claude_accounts(*order)
                    out, asked = self.init(typed, "~/code", "")
                    self.assertIn("%s (Anthropic), %s (Anthropic), codex (OpenAI)" % order, asked[0])
                    self.assertIn("in the order to try", asked[0])
                    self.assertEqual(self.auto(), ["model", typed])

    def test_two_accounts_of_one_tool_or_all_of_them_are_asked_again(self):
        for typed in ("work claude", "claude, codex, work", "all"):
            with self.subTest(typed=typed):
                self.two_claude_accounts("work", "claude")
                out, asked = self.init(typed, "codex, work", "~/code", "")
                self.assertEqual(len(asked), 4)
                self.assertIn("never switches between", out)
                self.assertEqual(self.auto(), ["model", "codex", "work"])

    def test_unknown_names_are_asked_again(self):
        self.tools = ["claude", "codex"]
        out, asked = self.init("y", "agy", "codex, gemini", "codex", "~/code", "")
        self.assertEqual(len(asked), 6)
        self.assertIn("Not one of these names: y", out)
        self.assertEqual(self.settings()["contexts"]["projects"]["auto"], ["model", "codex"])

    def test_allowed_tool_and_folders_make_one_context(self):
        self.tools = ["claude", "codex", "agy"]
        out, asked = self.init("codex", "~/code, %s" % (WORK), "")
        self.assertEqual(len(asked), 3)
        self.assertIn("(for example ~/code, ~/work; Enter for none)", asked[1])
        self.assertIn("never send work to another tool", out)
        self.assertEqual(self.settings()["contexts"], {"projects": {"label": "Projects", "paths": ["~/code", str(WORK)],
                                                                    "accounts": ["claude", "codex", "agy"], "auto": ["model", "codex"]}})
        last = out.strip().splitlines()[-2:]
        self.assertEqual(last[0], "Next: open a new terminal and run claude")
        self.assertIn("type /hooks", last[1])

    def test_no_folder_means_no_context(self):
        self.tools = ["claude", "codex"]
        out, asked = self.init("codex", "", "")
        self.assertEqual((len(asked), self.settings()["contexts"]), (3, {}))

    def test_folders_that_do_not_exist_or_cover_everything_are_asked_again(self):
        self.tools = ["claude", "codex"]
        out, asked = self.init("codex", "~/code, ~/nope", "~", "", "/", "n", str(self.HOME.parent), "", "~/code", "")
        self.assertIn("No such folder: ~/nope", out)
        self.assertEqual(sum("everything" in q for q in asked), 3)
        self.assertEqual(self.settings()["contexts"]["projects"]["paths"], ["~/code"])

    def test_home_needs_an_explicit_yes(self):
        self.tools = ["claude", "codex"]
        self.init("codex", "~", "y", "")
        self.assertEqual(self.settings()["contexts"]["projects"]["paths"], ["~"])

    def test_no_changes_without_a_yes(self):
        for answers, code in ((("n",), 0), ((), 1)):
            out, asked = self.init(*answers)
            self.assertEqual((len(asked), self.code), (1, code))
            self.assertFalse(self.hooked() or self.rc.exists() or base.CONFIG.exists())
            self.assertNotIn("open a new terminal", out)

    def test_no_config_when_the_input_ends_before_the_last_answer(self):
        self.tools = ["claude", "codex"]
        for answers in ((), ("codex",), ("codex", "~/code")):
            out, asked = self.init(*answers)
            self.assertEqual((len(asked), self.code), (len(answers) + 1, 1))
            self.assertFalse(base.CONFIG.exists() or self.hooked() or self.rc.exists())
            self.assertIn("nothing was changed", out.lower())

    def test_a_tool_refused_once_can_be_allowed_later(self):
        self.tools = ["claude", "codex"]
        self.init("n", "")
        before = self.files()
        with self.assertRaisesRegex(base.ConfigError, "limithop init"):
            settings.apply(self.settings(), "auto.projects.codex", "on")
        self.assertEqual((len(self.init("n")[1]), self.files()), (1, before))
        out, asked = self.init("codex", "~/code", "")
        self.assertEqual((len(asked), self.code), (3, 0))
        self.assertEqual(self.settings()["contexts"]["projects"]["auto"], ["model", "codex"])
        self.assertEqual(self.init()[1], [])

    def test_hooks_without_the_shell_file(self):
        out, asked = self.init("h")
        self.assertIn("h: hooks only", asked[0])
        self.assertTrue(self.hooked())
        self.assertFalse(self.rc.exists())
        self.assertIn(self.line, out)
        self.assertEqual(out.strip().splitlines()[-1], "Next: after adding the line above, open a new terminal and run claude")

    def test_init_on_a_finished_setup_asks_and_changes_nothing(self):
        self.tools = ["claude", "codex"]
        self.init("codex", "~/code", "")
        before = self.files()
        out, asked = self.init()
        self.assertEqual((asked, self.files()), ([], before))
        self.assertIn("type /hooks", out)
        state = core.session_file("codex", "s")
        base.write_json(state, {"account": "codex"})
        os.utime(state, (time.time() + 60,) * 2)
        self.assertNotIn("type /hooks", self.init()[0])

    def test_hooks_of_others_added_later_do_not_bring_the_question_back(self):
        self.init("")
        path = self.HOME / ".claude/settings.json"
        data = base.read_json(path)
        data["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "other"}]})
        base.write_json(path, data)
        before = self.files()
        self.assertEqual((self.init()[1], self.files()), ([], before))

    def test_yes_never_turns_on_a_tool_or_edits_the_shell_file(self):
        self.tools = ["claude", "codex"]
        out, asked = self.init(args=["--yes"])
        self.assertEqual((asked, self.settings()["contexts"]), ([], {}))
        self.assertTrue(self.hooked() and self.hooked("codex"))
        self.assertFalse(self.rc.exists())
        self.assertIn(self.line, out)
        self.assertIn("--shell", out)
        out, asked = self.init(args=["--yes", "--shell"])
        self.assertEqual(asked, [])
        self.assertEqual(self.rc.read_text(), self.line + "\n")

    # ---------- the shell file ----------

    def edit(self, before, answer="", rc=None):
        """init over a shell file with these bytes. Returns its bytes after."""
        rc = rc or self.rc
        if before is not None:
            rc.write_bytes(before)
        self.out, self.asked = self.init(*([answer] if answer is not None else []))
        return rc.read_bytes()

    GUARDS = b"case $- in *i*) ;; *) return;; esac\nf() {\nreturn\n}\nexec 2>&2\nif false; then\nexit\nfi\n"

    def test_every_other_byte_is_kept(self):
        line = self.line.encode()
        for before, want in ((b"a=1", b"a=1\n" + line + b"\n"), (b"a=1\r\nb=2\r\n", b"a=1\r\nb=2\r\n" + line + b"\n"),
                             (b"\xff\n\n", b"\xff\n\n" + line + b"\n"), (b"", line + b"\n"),
                             (b"# " + self.DOCUMENTED.encode() + b"\n", b"# " + self.DOCUMENTED.encode() + b"\n" + line + b"\n"),
                             (self.GUARDS, self.GUARDS + line + b"\n")):
            with self.subTest(before=before):
                base.CONFIG.unlink(missing_ok=True)
                self.assertEqual(self.edit(before), want)
                self.limithop("uninstall")
                self.assertEqual(self.rc.read_bytes(), before)

    def test_link_and_permissions_stay_and_a_backup_is_made(self):
        real = self.HOME / "dotfiles/zshrc"
        real.parent.mkdir()
        real.write_bytes(b"a=1\n")
        real.chmod(0o640)
        self.rc.symlink_to(real)
        self.edit(None)
        self.assertTrue(self.rc.is_symlink())
        self.assertEqual((real.stat().st_mode & 0o777, real.read_text()), (0o640, "a=1\n" + self.line + "\n"))
        self.assertIn(str(real), self.out)
        self.assertIn(b"a=1\n", [p.read_bytes() for p in (base.STATE_DIR / "backup").iterdir()])

    def test_a_shell_file_that_cannot_be_written_is_left(self):
        self.rc.write_text("a=1\n")
        self.rc.chmod(0o444)
        self.addCleanup(self.rc.chmod, 0o644)
        self.assertEqual(self.edit(None), b"a=1\n")
        self.assertIn("did not change", self.out)
        self.assertIn(self.line, self.out)
        self.assertTrue(self.hooked())

    def test_the_old_documented_line_is_replaced(self):
        for old in (self.OLD, self.DOCUMENTED):  # limithop is not on PATH here, so the bare name would not be found.
            with self.subTest(old=old):
                base.CONFIG.unlink(missing_ok=True)
                after = self.edit(("a=1\n  %s\nb=2\n%s\n" % (old, self.OLD)).encode())
                self.assertEqual(after, ("a=1\n  %s\nb=2\n:\n" % self.line).encode())
                self.assertIn("replaces", self.out)
                self.limithop("uninstall")
                self.assertEqual(self.rc.read_bytes(), b"a=1\n  :\nb=2\n:\n")

    def test_an_old_line_with_a_carriage_return_is_not_rewritten(self):
        before = (self.OLD + "\r\n").encode()  # fi before a carriage return is no fi.
        self.assertEqual(self.edit(before), before)
        self.assertIn("would not pass", self.out)

    def test_the_documented_line_stays_when_limithop_is_on_path(self):
        os.environ["PATH"] = "%s:/usr/bin:/bin" % (ROOT / "bin")
        before = (self.DOCUMENTED + "\n").encode()
        self.assertEqual(self.edit(before), before)
        self.assertNotIn("adds", self.out)
        self.assertEqual(self.out.strip().splitlines()[-1], "Next: open a new terminal and run claude")

    def test_a_hand_written_line_is_left_alone(self):
        for mine in ('[ -t 1 ] && eval "$(limithop shell-init)"', "source <(~/.local/bin/limithop shell-init)"):
            with self.subTest(mine=mine):
                shutil.rmtree(self.HOME / ".claude", ignore_errors=True)  # So that there is something to ask about.
                before = (mine + "\n" + self.OLD + "\n").encode()
                self.assertEqual(self.edit(before), before)
                self.assertIn(mine, self.out)

    def test_a_line_in_another_file_of_the_shell_is_not_repeated(self):
        profile = self.HOME / ".zshenv"
        profile.write_text(self.line + "\n")
        self.init("")
        self.assertFalse(self.rc.exists())

    def test_the_file_follows_the_shell(self):
        def target(shell, platform="linux", files=(), **env):
            for f in (".zshrc", ".bashrc", ".bash_profile", ".bash_login", ".profile"):
                (self.HOME / f).unlink(missing_ok=True)
            for f in files:
                (self.HOME / f).write_text("x\n")
            with mock.patch.dict(os.environ, SHELL=shell, **env), mock.patch.object(shellrc.sys, "platform", platform):
                found = shellrc.target()
            return found and str(found.relative_to(self.HOME))
        self.assertEqual(target("/usr/bin/zsh"), ".zshrc")
        self.assertEqual(target("/bin/zsh", ZDOTDIR=str(self.HOME / "z")), "z/.zshrc")
        self.assertEqual(target("/bin/bash"), ".bashrc")
        self.assertEqual(target("/bin/bash", "darwin"), ".bash_profile")
        self.assertEqual(target("/bin/bash", "darwin", [".profile", ".bashrc"]), ".profile")  # A new .bash_profile would hide it.
        self.assertEqual(target("/bin/bash", "darwin", [".profile", ".bash_profile"]), ".bash_profile")
        self.assertIsNone(target("/opt/homebrew/bin/fish"))
        self.assertIsNone(target(""))

    def test_bash_on_macos_counts_bashrc_only_when_it_is_read(self):
        os.environ["SHELL"] = "/bin/bash"
        self.patch(shellrc.sys, "platform", "darwin")
        bashrc, profile = self.HOME / ".bashrc", self.HOME / ".bash_profile"
        bashrc.write_text(self.line + "\n")
        profile.write_text(". ~/.bashrc\n")
        self.init("")
        self.assertEqual(profile.read_text(), ". ~/.bashrc\n")
        profile.write_text("x=1\n")
        self.init("")
        self.assertEqual(profile.read_text(), "x=1\n" + self.line + "\n")

    def test_fish_gets_instructions(self):
        os.environ["SHELL"] = "/opt/homebrew/bin/fish"
        out, asked = self.init("")
        self.assertTrue(self.hooked())
        self.assertIn("function claude; %s run claude -- $argv; end" % shlex.quote(str(ROOT / "bin/limithop")), out)
        self.assertFalse(self.rc.exists())

    # ---------- uninstall and doctor ----------

    def test_uninstall_removes_only_the_line_init_wrote(self):
        self.edit(b"a=1\n")
        self.rc.write_bytes(self.rc.read_bytes() + b"b=2\n")
        out, _ = self.limithop("uninstall")
        self.assertEqual(self.rc.read_bytes(), b"a=1\nb=2\n")
        self.assertNotIn("Remove the limithop line", out)
        self.assertIn(str(self.rc), out)

    def test_uninstall_leaves_a_changed_or_hand_written_line(self):
        for written in (True, False):
            with self.subTest(written_by_init=written):
                shutil.rmtree(base.STATE_DIR, ignore_errors=True)
                self.rc.unlink(missing_ok=True)
                base.CONFIG.unlink(missing_ok=True)
                shutil.rmtree(self.HOME / ".claude", ignore_errors=True)
                if written:
                    self.edit(None)
                    self.rc.write_text(self.line + " # mine\n")
                else:
                    self.rc.write_text(self.line + "\n")
                before = self.rc.read_bytes()
                out, _ = self.limithop("uninstall")
                self.assertEqual(self.rc.read_bytes(), before)
                self.assertIn("Remove the limithop line", out)

    def test_doctor_reports_the_shell_line(self):
        def line():
            return next(l for l in self.limithop("doctor")[0].splitlines() if "shell line" in l)
        self.init("h")
        self.assertIn("not in", line())
        self.rc.write_text(self.OLD + "\n")
        self.assertIn("old", line())
        self.rc.write_text("x && " + self.OLD + "\n")
        self.assertIn("hand-written", line())
        self.rc.unlink()
        self.init("")
        os.environ["LIMITHOP_SHELL"] = str(os.getppid())  # As the shell that read the line and runs doctor.
        self.assertTrue(line().startswith("ok"))
        self.assertNotIn("FAIL limithop command", self.limithop("doctor")[0])  # The shell line provides it.

    def test_the_line_works_without_limithop_on_path(self):
        self.init("")
        base.write_json(base.CONFIG, config(accounts={n: {"tool": "claude"} for n in ("a", "if", "cd", "eval", "unalias", "command", "-a", "limithop", "test")},
                                            contexts={}))
        bindir = TMP / "setup bin"
        bindir.mkdir(exist_ok=True)
        fresh_executable(bindir / "claude", '#!/bin/sh\necho "claude $*"\n')
        env = dict(os.environ, PATH="%s:/usr/bin:/bin" % bindir, LIMITHOP_PYTHON=sys.executable)
        script = 'alias ll="ls"\n. %s\ncd /; a x; limithop --version; test 1 = 1 && echo alive; alias ll' % shlex.quote(str(self.rc))
        for shell in Installed.SHELLS:
            with self.subTest(shell=shell[0]):
                r = subprocess.run([*shell, script], capture_output=True, text=True, timeout=120, env=env, cwd=str(self.HOME))
                self.assertEqual(r.stdout.splitlines()[:3], ["claude x", cli.__version__, "alive"], r.stderr)
                self.assertIn("ll", r.stdout.splitlines()[3])
                self.assertNotIn("limithop run if", r.stderr)

    def test_a_line_init_wrote_for_another_place_is_replaced(self):
        self.edit(None)
        moved = 'eval "$(PYTHONPATH= /gone/limithop shell-init)"'
        for moved in ('eval "$(PYTHONPATH= /gone/limithop shell-init)"', self.guarded("/gone/limithop")):  # The earlier form too.
            with self.subTest(moved=moved):
                shutil.rmtree(self.HOME / ".claude", ignore_errors=True)
                base.write_json(shellrc.RECORD, {str(self.rc): {"line": moved, "lead": False, "appended": True, "shell": "zsh"}})
                self.assertEqual(self.edit((moved + "\n").encode()), (self.line + "\n").encode())
                self.limithop("uninstall")
                self.assertEqual(self.rc.read_bytes(), b"")  # Still the line init appended.

    def test_yes_does_not_suggest_adding_a_second_line(self):
        self.rc.write_text(self.OLD + "\n")
        out, _ = self.init(args=["--yes"])
        self.assertIn("older limithop line", out)
        self.assertEqual(out.strip().splitlines()[-1], "Next: after adding the line above, open a new terminal and run claude")
        self.assertNotIn("add this line", out)
        self.assertEqual(self.rc.read_text(), self.OLD + "\n")

    def test_a_shell_file_that_cannot_be_read_is_left(self):
        self.rc.write_text("a=1\n")
        self.rc.chmod(0o200)
        self.addCleanup(self.rc.chmod, 0o644)
        out, _ = self.init("")
        self.assertIn("did not change", out)
        self.rc.chmod(0o644)
        self.assertEqual(self.rc.read_text(), "a=1\n")

    def test_the_file_is_read_again_after_the_question(self):
        def answer(question):
            self.rc.write_text("typed meanwhile\n")
            return ""
        with mock.patch("builtins.input", answer), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["init"])
        self.assertEqual(self.rc.read_text(), "typed meanwhile\n" + self.line + "\n")

    def refused(self, before, why):
        self.rc.write_bytes(before)
        base.CONFIG.unlink(missing_ok=True)
        shutil.rmtree(self.HOME / ".claude", ignore_errors=True)
        out, _ = self.init("")
        self.assertEqual(self.rc.read_bytes(), before, out)
        self.assertIn(why, out)
        self.assertIn("  %s\n" % self.line, out)
        self.assertEqual(out.strip().splitlines()[-1], "Next: after adding the line above, open a new terminal and run claude")
        self.assertTrue(self.hooked())

    def test_nothing_is_appended_where_the_line_would_not_run_as_written(self):
        for before, why in ((b"a=1 \\\n", "middle of a line"), (b"a=1 \\", "middle of a line"), (b"a=1\r", "middle of a line"),
                            (b"true &&\n\n# end\n", "middle of a line"), (b"echo | # pipe\n", "middle of a line"),
                            (b"cat <<EOF\ntext\n", "here-document"), (b"cat <<-'END'\n", "here-document"), (b"if true\n", "syntax"),
                            (b"echo 'open\n", "syntax"), (b"exit\n", "line 1"), (b"a=1\nreturn 0\nb=2\n", "line 2"),
                            (b"exec fish\n", "line 1"), (b"f() { :; }\nexec /bin/sh -l\n", "line 2")):
            with self.subTest(before=before):
                self.refused(before, why)

    def test_a_line_that_is_there_but_not_reached_is_not_called_ready(self):
        for before in ("exit\n%s\n", "cat <<EOF\n%s\n"):
            with self.subTest(before=before):
                base.CONFIG.unlink(missing_ok=True)
                self.rc.write_text(before % self.line)
                out, _ = self.init("")
                self.assertEqual(out.strip().splitlines()[-1].split(",")[0], "Next: after adding the line above")

    def test_a_shell_file_that_fails_to_read_is_not_written(self):
        self.rc.write_text("a=1\n")
        real = Path.read_bytes

        def read(path):
            if path.name == ".zshrc":
                raise OSError(5, "Input/output error")
            return real(path)
        with mock.patch.object(Path, "read_bytes", read):
            out, _ = self.init("")
        self.assertEqual(self.rc.read_text(), "a=1\n")
        self.assertIn("Input/output error", out)
        self.assertNotIn("Shell file updated", out)

    def test_a_change_just_before_the_file_is_replaced_is_kept(self):
        self.rc.write_text("a=1\n")
        clone = shellrc._clone

        def meanwhile(source, to):
            clone(source, to)
            self.rc.write_text("b=2\n")
        self.patch(shellrc, "_clone", meanwhile)
        out, _ = self.init("")
        self.assertEqual(self.rc.read_text(), "b=2\n")
        self.assertIn("changed", out)
        self.assertEqual(list(self.HOME.glob(".*.zshrc*")) + list(self.HOME.glob("..zshrc*")), [])

    def test_the_record_comes_first(self):
        self.rc.write_text("a=1\n")
        real = base.write_json

        def write(path, *a):
            if Path(path).name == "shell.json":
                raise OSError(28, "No space left on device")
            return real(path, *a)
        self.patch(shellrc, "write_json", write)
        out, _ = self.init("")
        self.assertEqual(self.rc.read_text(), "a=1\n")
        self.assertIn("No space left", out)

    def test_a_shell_file_of_another_user_is_left(self):
        self.rc.write_text("a=1\n")
        real = os.stat

        def stat(path, *a, **kw):
            st = real(path, *a, **kw)
            return os.stat_result(st[:4] + (st.st_uid + 1,) + st[5:]) if str(path).endswith(".zshrc") else st
        with mock.patch.object(shellrc.os, "stat", stat):
            out, _ = self.init("")
        self.assertEqual(self.rc.read_text(), "a=1\n")
        self.assertIn("another user", out)

    @unittest.skipUnless(sys.platform == "darwin" or hasattr(os, "setxattr"), "no extended attributes here")
    def test_extended_attributes_and_acls_stay(self):
        self.rc.write_text("a=1\n")
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-w", "user.mine", "kept", str(self.rc)], check=True)
            subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(self.rc)], check=True)

            def look():
                return (subprocess.run(["/usr/bin/xattr", "-p", "user.mine", str(self.rc)], capture_output=True, text=True).stdout,
                        subprocess.run(["/bin/ls", "-le", str(self.rc)], capture_output=True, text=True).stdout.splitlines()[1:])
        else:
            os.setxattr(self.rc, "user.mine", b"kept")

            def look():
                return os.getxattr(self.rc, "user.mine")
        before = look()
        self.init("")
        self.assertIn(self.line, self.rc.read_text())
        self.assertEqual(look(), before)

    def test_removing_the_line_never_leaves_broken_syntax(self):
        os.environ["SHELL"] = "/bin/bash"
        self.patch(shellrc.sys, "platform", "linux")
        rc = self.HOME / ".bashrc"
        self.init("")
        rc.write_text("if true; then\n%s\nfi\n" % self.line)  # Moved into a block by the user.
        self.limithop("uninstall")
        self.assertEqual(rc.read_text(), "if true; then\n:\nfi\n")

    def test_an_old_line_inside_a_here_document_is_left_as_text(self):
        before = "%s\ncat <<EOF\n%s\nEOF\n" % (self.line, self.OLD)
        self.assertEqual(self.edit(before.encode()), before.encode())

    def test_uninstall_removes_the_empty_file_init_made_and_names_the_backups(self):
        self.init("")
        out, _ = self.limithop("uninstall")
        self.assertFalse(self.rc.exists())
        self.assertIn(str(base.STATE_DIR / "backup"), out)
        self.rc.write_text("")  # The user's own empty file stays.
        self.init("")
        self.limithop("uninstall")
        self.assertEqual(self.rc.read_text(), "")

    def test_a_removed_limithop_is_silent_at_shell_start(self):
        r = subprocess.run(["sh", "-c", self.guarded("/gone/limithop") + "\necho ok"], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.stdout, r.stderr), ("ok\n", ""))

    def test_zdotdir_set_in_zshenv_makes_the_file_doubtful(self):
        (self.HOME / ".zshenv").write_text("ZDOTDIR=~/.config/zsh\n")
        out, _ = self.init("")
        self.assertFalse(self.rc.exists())
        self.assertIn("ZDOTDIR", out)

    def test_a_line_in_a_file_bash_does_not_read_does_not_count(self):
        os.environ["SHELL"] = "/bin/bash"
        self.patch(shellrc.sys, "platform", "darwin")
        profile, login = self.HOME / ".profile", self.HOME / ".bash_profile"
        profile.write_text(self.line + "\n")
        login.write_text("x=1\n")
        self.init("")
        self.assertEqual(login.read_text(), "x=1\n" + self.line + "\n")
        login.write_text("source ~/.profile\n")
        self.init()
        self.assertEqual(login.read_text(), "source ~/.profile\n")

    def test_shell_word_accounts_are_noted_by_init_and_doctor(self):
        base.write_json(base.CONFIG, config(accounts={"claude": {"tool": "claude"}, "test": {"tool": "claude"}}, contexts={}))
        self.assertIn("limithop run test", self.init("")[0])
        self.assertIn("limithop run test", self.limithop("doctor")[0])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.limithop("shell-init")
        self.assertEqual(err.getvalue(), "")

    def test_doctor_suggests_the_mcp_server_until_it_is_registered(self):
        self.init("")
        self.assertIn("limithop mcp install", self.limithop("doctor")[0])

    def test_inits_at_the_same_time_keep_the_record(self):
        go = TMP / "go"
        shutil.rmtree(go, ignore_errors=True)
        go.mkdir()
        # Real processes, started together, slowed where they read the record and write the file so that they overlap.
        code = ("import os, sys, time; sys.path.insert(0, %r); from limithop import cli, shellrc; write, records = shellrc._write, shellrc._records\n"
                "shellrc._write = lambda *a: (time.sleep(1), write(*a))[1]\n"
                "shellrc._records = lambda: (records(), time.sleep(0.5))[0]\n"
                "open(os.path.join(%r, str(os.getpid())), 'w').close()\n"
                "while len(os.listdir(%r)) < 4: time.sleep(0.01)\n"
                "sys.exit(cli.main(['init', '--yes', '--shell']))") % (str(ROOT / "src"), str(go), str(go))
        self.init("n")
        base.write_json(base.CONFIG, config(accounts={"claude": {"tool": "claude"}}, contexts={}))
        running = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(4)]
        results = [(p.communicate(timeout=120), p.returncode) for p in running]
        self.assertEqual([c for _, c in results], [0] * 4, results)
        self.assertEqual(self.rc.read_text(), self.line + "\n")
        self.assertEqual(base.read_json(shellrc.RECORD)[str(self.rc)]["line"], self.line)
        self.limithop("uninstall")
        self.assertFalse(self.rc.exists())

    def test_a_record_stays_when_its_line_is_in_the_file_after_a_failed_write(self):
        write = shellrc._write

        def then_fails(*a):
            write(*a)
            raise OSError(5, "late error")
        self.patch(shellrc, "_write", then_fails)
        self.init("")
        self.assertEqual(base.read_json(shellrc.RECORD)[str(self.rc)]["line"], self.line)

    def test_many_functions_that_return_do_not_refuse_the_file(self):
        before = "".join("f%d() {\nreturn\n}\n" % i for i in range(60))
        self.assertEqual(self.edit(before.encode()).decode(), before + self.line + "\n")

    def test_left_over_temporary_files_of_ours_are_removed_and_no_others(self):
        ours, other = self.HOME / "..zshrc.limithop-tmp.ab_12xyz", self.HOME / "..zshrcab_12xyz"
        longer = self.HOME / "..zshrc.limithop-tmp.ab_12xyz.bak"
        for f in (ours, other, longer):
            f.write_text("x")
        self.init("")
        self.assertEqual([f.exists() for f in (ours, other, longer)], [False, True, True])

    def test_uninstall_says_turned_off_for_a_line_it_does_not_delete(self):
        self.rc.write_text(self.OLD + "\n")
        self.init("")
        out, _ = self.limithop("uninstall")
        self.assertEqual(self.rc.read_text(), ":\n")
        self.assertIn("Shell line turned off: %s" % self.rc, out)
        self.assertNotIn("Shell line removed", out)

    def test_doctor_says_when_the_line_is_not_active_in_this_terminal(self):
        self.init("")
        base.write_json(base.CONFIG, config(accounts={"a": {"tool": "claude"}}, contexts={}))
        base.write_json(base.CACHE, {"_at": time.time()})
        rc = shlex.quote(str(self.rc))
        env = dict(os.environ, LIMITHOP_PYTHON=sys.executable)
        env.pop("LIMITHOP_SHELL", None)
        doctor = "%s doctor; :" % self.command  # The ":" keeps a shell from replacing itself with the last command.
        for shell in (["bash", "--norc", "--noprofile", "-c"], ["zsh", "-f", "-c"]):
            if not shutil.which(shell[0]):
                continue
            nested = "%s -c %s; :" % (" ".join(shell[:-1]), shlex.quote(doctor))
            for script, active in ((". %s; %s" % (rc, doctor), True), (doctor, False), (". %s; %s" % (rc, nested), False),
                                   (". %s; limithop doctor; :" % rc, True),
                                   # A function in a pipeline or a substitution runs in a copy of the shell.
                                   (". %s; limithop doctor | cat; :" % rc, True), (". %s; x=$(limithop doctor); echo \"$x\"" % rc, True),
                                   (". %s; %s -c %s; :" % (rc, " ".join(shell[:-1]), shlex.quote("%s doctor | cat; :" % self.command)), False)):
                with self.subTest(shell=shell[0], script=script):
                    r = subprocess.run([*shell, script], capture_output=True, text=True, timeout=120, env=env, cwd=str(self.HOME))
                    line = next(l for l in r.stdout.splitlines() if "shell line" in l)
                    self.assertEqual("not active in this terminal" in line, not active, line)
                    self.assertTrue(line.startswith("ok" if active else "note"), line)

    def test_the_marker_does_not_reach_the_tools(self):
        with mock.patch.dict(os.environ, LIMITHOP_SHELL="1"):
            for t in REGISTRY.values():
                self.assertNotIn("LIMITHOP_SHELL", t.env({"tool": t.name}))
                self.assertNotIn("LIMITHOP_SHELL", t.clean_env({"tool": t.name}))

    def test_every_word_of_these_shells_is_refused(self):
        for shell, script in (("bash", "compgen -b; compgen -k"), ("zsh", "print -l ${(k)builtins} $reswords")):
            if shutil.which(shell):
                words = subprocess.run([shell, "-f" if shell == "zsh" else "--norc", "-c", script], capture_output=True, text=True, timeout=60).stdout.split()
                usable = {w for w in words if w.replace("-", "").replace("_", "").isalnum()}
                self.assertEqual(usable - shellrc.WORDS, set(), shell)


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


class LimitSamples(Base):
    """What the three tools may say at a limit, and near one, through the paths a real one takes.

    "docs" marks wording of the Claude Code documentation (code.claude.com/docs/en/errors and /hooks). Everything
    else is invented: for Codex and agy from the field names tools.py reads, so those samples show what limithop does
    with them, not that the tool sends them.
    """

    # (source, error, text, blocked scope: None, "*" or a model)
    CLAUDE = [
        ("docs", "rate_limit", "You've hit your session limit · resets 3:45pm", "*"),
        ("docs", "rate_limit", "You've hit your weekly limit · resets Mon 12:00am", "*"),
        ("docs", "rate_limit", "You've hit your Opus limit · resets 3:45pm", "opus"),
        ("docs", "rate_limit", "You've hit your Sonnet limit · resets 3:45pm", "sonnet"),
        ("docs", "rate_limit", "You've hit your monthly spend limit · raise it at <url>", "*"),
        ("docs", "rate_limit", "You've hit your individual spend limit · ask your admin for a higher limit", "*"),
        ("docs", "rate_limit", "You've hit your org's monthly spend limit · visit <url> to raise it", "*"),
        ("docs", "rate_limit", "You've hit your team's shared budget · ask your admin to raise it at <url>", "*"),
        ("docs", "rate_limit", "spend limit reached · resets Dec 1", "*"),
        ("docs", "billing_error", "Credit balance is too low", "*"),
        ("docs", "rate_limit", "Out of usage credits · waiting for auto-reload", "*"),
        ("docs", "rate_limit", "Fable limit reached · continuing on Fable 5.1 uses usage credits, and the prompt to confirm "
                               "went unanswered · nothing was sent · ...", "fable"),
        ("docs", "rate_limit", "API Error: Server is temporarily limiting requests (not your usage limit)", None),
        ("docs", "rate_limit", "API Error: Request rejected (429) · this may be a temporary capacity issue. ...", None),
        ("docs", "rate_limit", "API Error: Rate limit reached", None),  # The example of the hook, a 429.
        ("docs", "server_error", "API Error: Repeated 529 Overloaded errors. The API is at capacity ...", None),
        ("docs", "server_error", "API Error: 500 Internal server error. ...", None),
        ("docs", "server_error", "Request timed out", None),
        ("docs", "authentication_failed", "Not logged in · Please run /login", None),
        ("docs", "authentication_failed", "Login expired · Please run /login", None),
        ("docs", "unknown", "Unable to connect to API. Check your internet connection", None),
        ("docs", "invalid_request", "API Error: Usage credits required for 1M context · ...", None),
        ("invented", "rate_limit", "You've hit your 5-hour limit · resets 3pm", "*"),
        ("invented", "rate_limit", "5-hour limit reached, resets 3pm", "*"),
        ("invented", "rate_limit", "usage limit reached (sample)", "*"),
        ("invented", "rate_limit", "You've hit your limit (sample), resets 3pm", "*"),
        ("invented", "rate_limit", "You've hit your limit (sample), upgrade to keep using Claude", "*"),
        ("invented", "rate_limit", "You've hit your Fable 5 limit · resets 3pm", "fable"),
        ("invented", "rate_limit", "Weekly token limit reached", "*"),
        ("invented", "rate_limit", "Daily token limit reached, resets 9am", "*"),
        ("invented", "rate_limit", "Token limit reached · resets 9am", "*"),
        ("invented", "rate_limit", "Weekly rate limit reached", "*"),
        ("invented", "rate_limit", "Rate limit reached, retry in 12s", None),
        ("invented", "rate_limit", "Rate limit reached. Please retry after 2 minutes.", None),
        ("invented", "rate_limit", "usage limit reached (sample), retry in 90 seconds", None),
        ("invented", "rate_limit", "usage limit reached (sample), retry in 3600s", "*"),
        ("invented", "rate_limit", "usage limit reached (sample), retry in 86400 seconds", "*"),
        ("invented", "rate_limit", "Usage limit: 50 requests per minute", None),
        ("invented", "rate_limit", "You've hit your weekly limit, retry in 30s", "*"),
        ("invented", "rate_limit", "API Error: 429 Too Many Requests", None),
        ("invented", "server_error", "I stopped: the usage limit was reached.", None),
        ("invented", "rate_limit", "", None),
        ("invented", None, "You've hit your weekly limit", None),
        ("invented", "rate_limit", "사용 한도에 도달했습니다", None),  # Other languages are not recognised.
    ]

    def fresh(self, account="a", tool="claude", **levels):
        for f in (base.STATE_DIR / "blocked.json", base.RUNS / "t/request.json", base.RUNS / "t/session.json"):
            if f.exists():
                f.unlink()
        put_usage(**(levels or {"a": (40, 50), "codex": 5, "agy": 5}))
        self.patch(hook, "notify", lambda *a: None)
        self.patch(supervisor, "notify", lambda *a: None)
        return self.supervise(account, tool)

    def blocked(self):
        return sorted(k.split("|")[1] for k in base.read_json(base.STATE_DIR / "blocked.json", {}) or {})

    def stop_failure(self, error, text, model="claude-fable-5-2", **more):
        d = self.fresh()
        payload = {"hook_event_name": "StopFailure", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript(model),
                   "error": error, "last_assistant_message": text}
        hook.handle("claude", dict(payload, **more))
        return self.blocked(), base.read_json(d / "request.json")

    def check(self, scope, blocked, request):
        self.assertEqual(blocked, [scope] if scope else [])
        self.assertEqual(request is not None, scope is not None)  # A hop follows a limit, and nothing else.

    def test_claude_samples(self):
        for source, error, text, scope in self.CLAUDE:
            with self.subTest(source=source, error=error, text=text):
                model = "claude-%s-5" % scope if scope in ("opus", "sonnet") else "claude-fable-5-2"
                more = {"error_details": "429 Too Many Requests"} if text == "API Error: Rate limit reached" else {}
                self.check(scope, *self.stop_failure(error, text, model, **more))

    def test_model_limit_hops_to_another_model_and_a_full_one_to_another_tool(self):
        for text, option in (("You've hit your Fable limit", ("model", "a")), ("You've hit your weekly limit", ("tool", "codex")),
                             ("You've hit your 5-hour limit", ("tool", "codex"))):
            request = self.stop_failure("rate_limit", text)[1]
            self.assertEqual((request["option"]["kind"], request["option"]["account"]), option, text)

    def test_limit_of_a_model_is_scoped_even_if_the_last_answer_came_from_another(self):
        self.assertEqual(self.stop_failure("rate_limit", "You've hit your Fable limit", "claude-opus-5-5")[0], ["fable"])

    def test_hop_after_a_model_limit_is_chosen_for_that_model(self):
        # The last answer came from Opus, the limit is Fable's: Opus on the same account is the next stop.
        request = self.stop_failure("rate_limit", "You've hit your Fable limit", "claude-opus-5-5")[1]
        self.assertEqual((request["option"]["kind"], request["option"]["model"]), ("model", "opus"))

    def test_limit_of_a_window_does_not_become_a_model_when_the_model_is_unknown(self):
        for word in ("5-hour", "monthly", "daily"):
            self.fresh()
            core.mark_blocked("a", "", "You've hit your %s limit" % word)
            self.assertTrue(core.is_blocked("a"), word)

    def test_nested_and_unattended_agents_do_not_move_the_session(self):
        self.check(None, *self.stop_failure("rate_limit", "You've hit your weekly limit", agent_id="sub-1"))

    def test_same_limit_reported_twice_asks_once(self):
        first = self.stop_failure("rate_limit", "You've hit your weekly limit")[1]
        hook.handle("claude", {"hook_event_name": "StopFailure", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript(),
                               "error": "rate_limit", "last_assistant_message": "You've hit your weekly limit"})
        self.assertEqual((base.read_json(base.RUNS / "t/request.json"), self.blocked()), (first, ["*"]))

    def test_talking_about_a_limit_is_not_one(self):
        self.fresh()
        self.prompt("why does it say usage limit reached? You've hit your weekly limit")
        hook.handle("claude", {"hook_event_name": "SessionStart", "source": "resume", "session_id": "s1", "cwd": str(WORK),
                               "transcript_path": transcript()})
        self.assertEqual(self.blocked(), [])

    def test_malformed_error_text_still_counts(self):
        self.check("*", *self.stop_failure("rate_limit", {"message": "You've hit your weekly limit"}))

    def looked_up(self, account, *levels):
        """One usage lookup of every account, with these (overall, Fable) levels for `account`."""
        for n, t in REGISTRY.items():
            rows = lambda acc, n=n: [{"name": "week", "used": levels[0], "resets": "", "kind": "main"}] + (
                [{"name": "Fable", "used": levels[1], "resets": "", "kind": "model"}] if len(levels) > 1 else [])
            self.patch(t, "usage", rows if account in (n, "a") else lambda acc: [])
        core.refresh(self.cfg)

    def test_block_is_lifted_when_a_lookup_shows_the_reset(self):
        for text, before, after in (("You've hit your Fable limit", (40, 100), (40, 0)), ("You've hit your weekly limit", (100, 50), (0, 0))):
            self.stop_failure("rate_limit", text)
            self.looked_up("a", *before)
            self.assertTrue(core.is_blocked("a", "claude-fable-5-2"), text)
            self.looked_up("a", *after)
            self.assertEqual(self.blocked(), [], text)

    def test_block_ends_after_an_hour_without_a_lookup(self):
        self.stop_failure("billing_error", "Credit balance is too low")
        later = time.time() + core.BLOCK_FOR + 1
        with mock.patch.object(time, "time", lambda: later):
            self.assertFalse(core.is_blocked("a"))

    # Codex: the last rate_limits of the rollout. All samples are invented.
    PAST, AHEAD = 1_000_000_000, 4_000_000_000

    @staticmethod
    def window(used, resets_at=4_000_000_000):
        return {"used_percent": used, "resets_at": resets_at}

    def rates(self, **over):
        return {"type": "token_count", "rate_limits": dict({
            "limit_id": "codex", "primary": self.window(10.0), "secondary": None, "rate_limit_reached_type": None}, **over)}

    def codex(self, *events):
        d = self.fresh("codex", "codex", a=(40, 50), codex=60, agy=5)
        rollout = d / "rollout.jsonl"
        rollout.write_text("\n".join(json.dumps({"type": "event_msg", "payload": e}) for e in (
            {"type": "task_started"}, *events, {"type": "task_complete"})))
        base.write_json(d / "session.json", {"launch": 1, "sid": "s1", "transcript": str(rollout), "cwd": str(WORK), "mode": ""})
        request = supervisor._limit_seen(self.cfg, d, base.read_json(d / "run.json"))
        return self.blocked(), request

    def test_codex_samples(self):
        w, other = self.window, {"limit_id": "codex_other", "primary": self.window(100.0)}
        samples = [
            ("5-hour window full", "*", [self.rates(primary=w(100.0))]),
            ("weekly window full", "*", [self.rates(secondary=w(100.0))]),
            ("both windows full", "*", [self.rates(primary=w(100.0), secondary=w(100.0))]),
            ("reached type set", "*", [self.rates(rate_limit_reached_type="primary")]),
            ("99.6 percent", None, [self.rates(primary=w(99.6))]),
            ("extra bucket full, main fine", None, [self.rates(), self.rates(**other)]),
            ("extra bucket after a full main one", "*", [self.rates(primary=w(100.0)), self.rates(**dict(other, primary=w(1.0)))]),
            ("window already reset", None, [self.rates(primary=w(100.0, self.PAST))]),
            ("reached type, window already reset", None, [self.rates(primary=w(100.0, self.PAST), rate_limit_reached_type="primary")]),
            ("one window reset, the other full", "*", [self.rates(primary=w(100.0, self.PAST), secondary=w(100.0))]),
            ("no reset time", "*", [self.rates(primary={"used_percent": 100.0})]),
            ("used_percent null next to a full window", "*", [self.rates(primary={"used_percent": None}, secondary=w(100.0))]),
            ("window of another type", None, [self.rates(primary="full")]),
            ("rate_limits of another type", None, [{"type": "token_count", "rate_limits": "full"}]),
            ("record without rate_limits after a full one", "*", [self.rates(primary=w(100.0)), {"type": "token_count", "rate_limits": None}]),
            ("an event that talks about it", None, [{"type": "task_complete", "message": "usage limit reached"}]),
        ]
        for name, scope, events in samples:
            with self.subTest(name):
                self.check(scope, *self.codex(*events))

    def test_codex_block_is_lifted_after_the_reset(self):
        self.codex(self.rates(primary=self.window(100.0)))
        self.looked_up("codex", 100)
        self.looked_up("codex", 0)
        self.assertEqual(self.blocked(), [])

    def test_codex_limit_record_quoted_in_a_message_is_not_one(self):
        d = self.fresh("codex", "codex")
        rollout = d / "rollout.jsonl"
        quoted = json.dumps({"type": "event_msg", "payload": self.rates(primary=self.window(100.0))})
        rollout.write_text(json.dumps({"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": quoted}]}}))
        self.assertFalse(REGISTRY["codex"].limit_reached(str(rollout)))

    def test_codex_limit_seen_by_the_stop_hook_and_the_poll_asks_once(self):
        self.codex(self.rates(primary=self.window(100.0)))
        d, rollout = base.RUNS / "t", base.RUNS / "t/rollout.jsonl"
        hook.handle("codex", {"hook_event_name": "Stop", "session_id": "s1", "cwd": str(WORK), "transcript_path": str(rollout)})
        self.assertEqual(base.read_json(d / "request.json")["option"]["account"], "agy")
        run = base.read_json(d / "run.json")
        self.assertIsNotNone(supervisor._limit_seen(self.cfg, d, run))
        self.assertIsNone(supervisor._limit_seen(self.cfg, d, run))

    def test_resumed_claude_session_that_ended_at_a_limit_is_not_blocked_again(self):
        self.fresh()
        path = Path(transcript())
        with path.open("a") as f:
            f.write("\n" + json.dumps({"type": "assistant", "isApiErrorMessage": True, "message": {
                "model": "<none>", "content": [{"type": "text", "text": "You've hit your weekly limit · resets Mon 12:00am"}]}}))
        for event in ({"hook_event_name": "SessionStart", "source": "resume"}, {"hook_event_name": "UserPromptSubmit", "prompt": "go on"}):
            hook.handle("claude", dict(event, session_id="s1", cwd=str(WORK), transcript_path=str(path)))
        self.assertEqual((self.blocked(), base.read_json(base.RUNS / "t/request.json")), ([], None))

    # agy: every text is invented.
    AGY = [
        ("RESOURCE_EXHAUSTED (code 429): quota reached (sample)", True),
        ("sample text: quota exhausted", True),
        ("usage limit reached; context limit reached", True),
        ({"code": 429, "status": "RESOURCE_EXHAUSTED"}, True),
        ("429 Too Many Requests", False),
        ("Rate limit reached", False),
        ("503 UNAVAILABLE: the model is overloaded", False),
        ("context limit reached", False),
        ("output token limit reached", False),
        ("maximum tool call limit reached", False),
        ("Server is temporarily limiting requests (not your usage limit)", False),
        ("", False),
        ("RESOURCE_EXHAUSTED: per-minute quota, retry in 7s", False),
        ("RESOURCE_EXHAUSTED: Please retry in 37.5s.", False),
        ("Quota exhausted, retry in 1m30s", False),
        ("RESOURCE_EXHAUSTED: per minute limit", False),
        ("RESOURCE_EXHAUSTED: daily limit reached, retry in 40s", True),
        ("5-hour limit reached, retry in 2 minutes", True),
        ("quota reached, retry in 90 minutes", True),
        ("quota reached, retry in 3h", True),
        ("Weekly token limit reached", True),
        ("monthly tokens limit reached", True),
        ("5-hour token limit reached", True),
        ("Token limit reached, resets 9am", True),
    ]

    def agy_stop(self, error, **more):
        d = self.fresh("agy", "agy")
        hook.handle("agy", dict({"hookEventName": "Stop", "conversationId": "s1", "rootConversationId": "s1", "workspacePaths": [str(WORK)],
                                 "transcriptPath": str(d / "none.jsonl"), "terminationReason": "ERROR", "error": error}, **more))
        return self.blocked(), base.read_json(d / "request.json")

    def test_agy_samples(self):
        for error, limit in self.AGY:
            with self.subTest(error=error):
                self.check("*" if limit else None, *self.agy_stop(error))

    def test_agy_other_endings_and_nested_conversations(self):
        self.check(None, *self.agy_stop("quota reached", terminationReason="DONE"))
        self.check(None, *self.agy_stop("quota reached", conversationId="s2"))


class SharedServer(Base):
    def helps(self, **kw):
        run = mock.Mock(**kw)
        self.patch(subprocess, "run", run)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return REGISTRY["agy"].supervised_args(), run, out.getvalue()

    def printed(self, stderr):
        return {"return_value": subprocess.CompletedProcess([], 0, stdout="", stderr=stderr)}

    def test_agy_is_kept_out_of_its_shared_server(self):
        self.assertEqual(self.helps(**self.printed("  --no-server  Run without one"))[0], ["--no-server"])

    def test_older_agy_without_the_flag_gets_no_argument(self):
        self.assertEqual(self.helps(**self.printed("  --sandbox  Run in a sandbox"))[::2], ([], ""))

    def test_agy_help_that_does_not_answer_is_reported(self):
        more, run, out = self.helps(side_effect=subprocess.TimeoutExpired("agy", 30))
        self.assertEqual((more, run.call_args[1]["timeout"]), ([], 30))
        self.assertIn("Could not check agy", out)

    def test_no_server_is_kept_and_server_is_not(self):
        self.assertEqual(REGISTRY["agy"].carry(["--no-server"]), ["--no-server"])
        self.assertIsNone(REGISTRY["agy"].carry(["--server"]))

    def test_a_longer_flag_is_not_taken_for_it(self):
        self.assertEqual(self.helps(**self.printed("  --no-server-log  Where the server logs"))[0], [])
        self.assertEqual(self.helps(**self.printed("Use --no-server, or attach."))[0], ["--no-server"])

    def test_what_asks_for_the_shared_server(self):
        asks = REGISTRY["agy"].wants_server
        for arg in ("--server", "-server", "--server=true", "--no-server=false", "-no-server=0"):
            self.assertEqual(asks(["--sandbox", arg]), arg)
        for args in (["--no-server"], ["-no-server"], ["--no-server=true"], ["--server=false"], ["--", "--server"], ["server"]):
            self.assertEqual(asks(args), "", args)

    def test_one_dash_spelling_is_kept_like_two(self):
        self.assertEqual(REGISTRY["agy"].carry(["-no-server"]), ["-no-server"])
        self.assertIsNone(REGISTRY["agy"].carry(["-server"]))

    def test_maintenance_commands_are_not_supervised(self):
        for tool, command in (("agy", "server"), ("agy", "agentview"), ("codex", "migrate-rollouts"), ("codex", "migrate-nfs-db")):
            self.assertFalse(REGISTRY[tool].interactive([command]), command)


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
        self.assertIn("not started through limithop, or cannot be matched", self.call("hop"))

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


# One stand-in for all three tools. It takes its tool from its file name. FAKE_START names the tool the run starts in
# (default claude) and FAKE_DO what happens there. Any other launch is the target of a hop: it just ends.
FAKE = r'''#!%(py)s
import json, os, subprocess, sys, time
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
start, do = os.environ.get("FAKE_START", "claude"), os.environ.get("FAKE_DO", "")
if args == ["--help"]:
    if name == "codex":
        print("--no-daemon")
    elif name == "agy":
        print("  --no-server  Run without a shared server", file=sys.stderr)  # agy prints its help there.
    sys.exit(0)
open(%(log)r, "a").write(json.dumps([name] + args) + "\n")
first = len(open(%(log)r).readlines()) == 1
# Without its flag, agy leaves hooks and MCP servers to a shared server. FAKE_SHARED does that to either tool.
shared = os.environ.get("FAKE_SHARED") or name == "agy" and "--no-server" not in args

def as_tool(cmd, depth=1, **kw):
    # A tool runs hooks and MCP servers as its own children, and limithop tells tools apart by the program name in
    # the process list. A script shows up as Python, so start them through a shell that carries the tool's name.
    for _ in range(depth):
        cmd = [os.path.join(%(shells)r, name), "-c", '"$@"; exit $?', name] + cmd
    if not shared:
        return subprocess.run(cmd, capture_output=True, text=True, **kw).stdout
    read, write = os.pipe()  # As from a server that was not started by this process: its parent is gone first.
    if os.fork() == 0:
        parent = os.getpid()
        if os.fork():
            os._exit(0)
        while os.getppid() == parent:
            time.sleep(0.01)
        os.write(write, subprocess.run(cmd, capture_output=True, text=True, **kw).stdout.encode())
        os._exit(0)
    os.close(write)
    os.wait()
    with os.fdopen(read) as f:
        return f.read()

# What each tool sends to its hooks, and where it keeps the conversation.
ROLLOUT = os.path.expanduser("~/.codex/sessions/2026/01/01/rollout-2026-01-01-s1.jsonl")
STEPS = "~/.gemini/antigravity-cli/brain/s1/transcript.jsonl"  # agy reports it with the ~.
MODEL = {"claude": "claude-fable-5-2", "codex": "gpt-6-codex", "agy": "Gemini 3.1 Pro"}[name]

def hook(event, depth=1, **kw):
    if name == "agy":
        kw.update(hookEventName=event, conversationId="s1", rootConversationId="s1", workspacePaths=[os.getcwd()],
                  transcriptPath=STEPS, modelName=MODEL)
    else:
        kw.update(hook_event_name=event, session_id="s1", cwd=os.getcwd(), transcript_path=%(tr)r if name == "claude" else ROLLOUT)
        if name == "codex":
            kw.update(model=MODEL, permission_mode="default")
    return as_tool([%(exe)r, "hook", name], depth, input=json.dumps(kw))

def submit(text, depth=1):
    "The user sends a prompt. True if the hook's answer stops the tool from working on it."
    if name == "agy":
        out = hook("PreInvocation", depth, lastUserInput="<USER_REQUEST>\n%%s\n</USER_REQUEST>" %% text, invocationNum=0)
    else:
        out = hook("UserPromptSubmit", depth, prompt=text)
    print("OUT", out, flush=True)
    d = json.loads(out or "{}")
    return d.get("terminationBehavior") == "terminate" if name == "agy" else d.get("decision") == "block"

def append(path, *records):
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))

def new_conversation():
    if name == "agy":
        path, records = STEPS, [{"type": "USER_INPUT", "content": "<USER_REQUEST>\nadd the export button\n</USER_REQUEST>"},
                                {"type": "PLANNER_RESPONSE", "model": MODEL, "content": "export half done"}]
    else:
        msg = lambda role, kind, text: {"type": "response_item", "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}
        path, records = ROLLOUT, [{"type": "session_meta", "payload": {"id": "s1", "cwd": os.getcwd(), "source": "cli"}},
                                  {"type": "turn_context", "payload": {"model": MODEL}},
                                  msg("user", "input_text", "add the export button"), msg("assistant", "output_text", "export half done")]
    if os.path.exists(os.path.expanduser(path)):
        os.remove(os.path.expanduser(path))
    append(path, *records)

def mcp_hop(to, depth=1):
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hop", "arguments": {"to": to, "next": "finish it"}}}
    env = dict(os.environ)
    if not os.environ.get("FAKE_MCP_ENV"):  # Codex does not pass its environment on to MCP servers.
        env = {k: v for k, v in env.items() if k in ("HOME", "PATH") or k.startswith("LIMITHOP_") and k != "LIMITHOP_RUN"}
    out = as_tool([%(exe)r, "mcp"], depth, input=json.dumps(call) + "\n", env=env)
    print("MCP", out, flush=True)
    return not json.loads(out)["result"]["isError"]

def wait_to_be_ended():
    time.sleep(30); sys.exit(9)

def hop_in_chat(to):
    accepted = mcp_hop(to)
    time.sleep(1.5); print("STILL HERE", flush=True)  # nothing may happen before the answer ends
    hook("Stop")
    if accepted:
        wait_to_be_ended()
    time.sleep(2); sys.exit(0)  # long enough for the supervisor to act, if it wrongly would

def codex_or_agy_session():
    new_conversation()
    hook("SessionStart", source="startup")
    if os.environ.get("FAKE_MCP"):
        hop_in_chat(os.environ["FAKE_MCP"])
    if do == "limit":
        if submit("-next 'task'"):
            sys.exit(8)
        if name == "agy":
            hook("Stop", terminationReason="ERROR", error="RESOURCE_EXHAUSTED: quota reached.")
        else:  # Codex calls no hook for this: it is only in the rollout file.
            full = {"limit_id": "codex", "primary": {"used_percent": 100.0}, "secondary": None}
            append(ROLLOUT, *[{"type": "event_msg", "payload": p} for p in (
                {"type": "task_started"}, {"type": "token_count", "rate_limits": full}, {"type": "task_complete"})])
        wait_to_be_ended()
    if do == "nested":  # A second copy of this tool, started by a command inside the session.
        submit("from the inner session", depth=2)
        mcp_hop("a", depth=2)
        hook("Stop", depth=2)
        time.sleep(2); print("OUTER STAYS", flush=True); sys.exit(0)
    if submit("-next 'task'"):
        wait_to_be_ended()
    if os.environ.get("FAKE_SHARED"):
        mcp_hop("a")
        hook("Stop")
        time.sleep(2); print("STILL THE SAME SESSION", flush=True); sys.exit(0)

if name == start != "claude":
    if first:
        codex_or_agy_session()
    elif "resume" in args or "--conversation" in args:
        hook("SessionStart", source="resume")
        prompts = [a.split("=", 1)[1] for a in args if a.startswith("--prompt-interactive=")]
        if name == "codex" and "--" in args:
            prompts = args[args.index("--") + 2:]  # after the session id
        if prompts and submit(prompts[0]):
            wait_to_be_ended()  # blocked again after coming back would leave the user stuck
if name == start == "claude" and "--resume" not in args:
    hook("SessionStart", source="startup")
    if os.environ.get("FAKE_MCP"):
        hop_in_chat(os.environ["FAKE_MCP"])
    submit("-next 'task'")
    wait_to_be_ended()
if name == start == "claude":
    hook("SessionStart", source="resume")
    if "--model" in args and submit(args[-1]):
        wait_to_be_ended()  # blocked again after a model switch would loop forever
    if os.environ.get("FAKE_LIMIT"):
        hook("StopFailure", error="rate_limit", last_assistant_message="You've hit your weekly limit")
        wait_to_be_ended()
if name == "claude" and start != "claude" and do.startswith("come back"):  # Claude fills up in turn.
    path = os.path.join(os.environ["LIMITHOP_STATE_DIR"], "usage.json")
    cache = json.load(open(path))
    cache["a"]["rows"][0]["used"] = 95
    if do == "come back":  # The first tool's account has room again, otherwise it stays full.
        cache[start]["rows"][0]["used"] = 5
    json.dump(cache, open(path, "w"))
    hook("SessionStart", source="startup")
    if submit("and now the tests"):
        wait_to_be_ended()
print("LAST", flush=True); sys.exit(int(os.environ.get("FAKE_" + name.upper(), "0")))
'''


def stand_in(log):
    """(stand-in script, folder of shells named like the tools), made once: macOS is slow to start a new executable."""
    script, shells = TMP / "standin", TMP / "shells"
    if not script.exists():
        shells.mkdir(exist_ok=True)
        for n in ("claude", "codex", "agy"):
            (shells / n).symlink_to("/bin/bash")
        fresh_executable(script, FAKE % {"py": sys.executable, "log": str(log), "tr": transcript(), "exe": str(ROOT / "bin/limithop"),
                                         "shells": str(shells)})
    return script, shells


class Driven(Base):
    """limithop run in a terminal of its own, with stand-ins for claude, codex and agy first on PATH."""

    def drive(self, keys=b"", args=(), missing=(), account="a", **env):
        bindir, log = TMP / "bin", TMP / "log"
        standin, shells = stand_in(log)
        transcript()  # The claude stand-in reports this file.
        for left in (".codex/sessions", ".gemini/antigravity-cli/brain"):  # Or later tests would list them as sessions.
            self.addCleanup(shutil.rmtree, TMP / "home" / left, ignore_errors=True)
        shutil.rmtree(bindir, ignore_errors=True)
        bindir.mkdir()
        log.write_text("")
        for n in ("claude", "codex", "agy"):  # All three, so that no installed tool is ever started.
            (bindir / n).symlink_to(standin)
        for n in missing:  # Looks present but cannot run.
            (bindir / n).unlink()
            (bindir / n).write_bytes(b"\x7fELF broken")
            (bindir / n).chmod(0o755)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(WORK)
            os.environ.update(env, PATH=str(bindir) + ":/usr/bin:/bin", LIMITHOP_PYTHON=sys.executable)
            os.execv(str(ROOT / "bin/limithop"), ["limithop", "run", account, "--", *args])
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
        os.close(fd)  # A supervisor waiting for its output to drain must get out, so that a slow machine fails instead of hanging.
        end = time.time() + 5
        while True:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            if time.time() > end:
                os.kill(pid, signal.SIGKILL)
            time.sleep(0.05)
        code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
        return code, out.decode("utf-8", "replace"), [json.loads(x) for x in log.read_text().splitlines()]

class EndToEnd(Driven):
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


class Elsewhere:
    """A run that starts in Codex or in agy. TOOL is that tool, OTHER the other of the two, `a` the Claude account."""
    TOOL = OTHER = ""

    def setUp(self):
        super().setUp()
        self.auto("a", "codex", "agy")

    def auto(self, *stops, **accounts):
        c = config()
        c["accounts"].update(accounts)
        c["contexts"]["w"].update(accounts=list(c["accounts"]), auto=["model", *stops])
        base.write_json(base.CONFIG, c)

    def levels(self, claude=5, own=95, other=5):
        put_usage(**{"a": claude, "b": 0, self.TOOL: own, self.OTHER: other})

    def go(self, **kw):
        return self.drive(account=self.TOOL, FAKE_START=self.TOOL, **kw)

    def started(self, tool, prompt):
        """The command that hands the work to another tool."""
        return {"claude": ["claude", "--", prompt], "codex": ["codex", "--no-daemon", "--", prompt],
                "agy": ["agy", "--no-server", "--prompt-interactive=" + prompt]}[tool]

    def back(self, prompt=None, extra=(), model=True):
        """The command that reopens the first session. agy is not given a model."""
        if self.TOOL == "codex":
            return ["codex", "resume", *(["-m", "gpt-6-codex"] if model else []), "--no-daemon", *extra, "--", "s1",
                    *([prompt] if prompt else [])]
        return ["agy", "--conversation", "s1", "--no-server", *extra, *(["--prompt-interactive=" + prompt] if prompt else [])]

    def handed_over(self, log, tool, ask, out):
        """The second launch is `tool`, with the memo of the first session and then what to do."""
        self.assertEqual([x[0] for x in log], [self.TOOL, tool], out)
        memo, = (base.STATE_DIR / "handoff/w").glob("*.md")
        self.assertEqual(log[1], self.started(tool, supervisor.handoff_prompt(memo, ask)), out)
        text = memo.read_text(encoding="utf-8")
        for part in ("Previous tool: " + self.TOOL, "add the export button", "export half done"):
            self.assertIn(part, text)

    def test_threshold_moves_the_prompt_to_claude(self):
        self.levels()
        code, out, log = self.go()
        self.handed_over(log, "claude", self.ASK, out)
        self.assertEqual(code, 0)
        self.assertEqual(list(base.RUNS.glob("*")), [])

    def test_threshold_moves_the_prompt_to_the_other_tool(self):
        self.levels(claude=95)
        code, out, log = self.go()
        self.handed_over(log, self.OTHER, self.ASK, out)

    def test_hop_asked_in_chat_starts_after_the_answer(self):
        # agy may or may not pass its environment to MCP servers; the run is found either way.
        for env in ({}, {"FAKE_MCP_ENV": "1"})[:2 if self.TOOL == "agy" else 1]:
            self.levels(own=10)
            shutil.rmtree(base.STATE_DIR / "handoff", ignore_errors=True)
            code, out, log = self.go(FAKE_MCP=self.OTHER, **env)
            self.handed_over(log, self.OTHER, "finish it", out)
            self.assertIn("STILL HERE", out)

    def test_cancelled_hop_from_chat_only_reopens_the_session(self):
        self.levels(own=10)
        code, out, log = self.go(FAKE_MCP="a", keys=b"n")
        self.assertEqual(log[1:], [self.back()], out)

    def test_limit_moves_on(self):
        self.levels(own=10)
        code, out, log = self.go(FAKE_DO="limit")
        self.handed_over(log, "claude", "Continue the interrupted work.", out)

    def test_cancel_returns_to_the_session_with_the_prompt(self):
        kept = ["--sandbox", "workspace-write"] if self.TOOL == "codex" else ["--sandbox"]
        self.levels()
        code, out, log = self.go(keys=b"n", args=kept)
        self.assertEqual(log[1:], [self.back(self.ASK, kept)], out)
        self.assertIn(self.ASK, out)
        self.assertEqual(code, 0)

    def returns_with_the_prompt(self, **kw):
        self.levels()
        code, out, log = self.go(**kw)
        self.assertEqual(log[-1], self.back(self.ASK), out)
        self.assertIn("Returning to the original session", out)
        self.assertEqual(code, 0)

    def test_target_that_dies_at_start_returns_with_the_prompt(self):
        self.returns_with_the_prompt(FAKE_CLAUDE="1")

    def test_target_that_cannot_run_returns_with_the_prompt(self):
        self.returns_with_the_prompt(missing=["claude"])

    def test_nested_tool_cannot_move_the_session(self):
        self.levels()
        code, out, log = self.go(FAKE_DO="nested")
        self.assertEqual([x[0] for x in log], [self.TOOL], out)
        self.assertIn("not started through limithop, or cannot be matched", out)
        self.assertIn("OUTER STAYS", out)

    def test_hooks_outside_the_session_move_nothing(self):
        self.levels()
        code, out, log = self.go(FAKE_SHARED="1")
        self.assertEqual((code, [x[0] for x in log]), (0, [self.TOOL]), out)
        self.assertNotIn("Moving this prompt", out)  # The prompt is not stopped with a hop that will not come.
        self.assertIn("not started through limithop, or cannot be matched", out)
        self.assertIn("STILL THE SAME SESSION", out)

    def test_second_account_of_the_same_service_is_never_used(self):
        self.auto("second", second={"tool": self.TOOL, "dir": "~/second"})
        self.levels()
        put_usage(**{"a": 5, self.TOOL: 95, "second": 1})
        code, out, log = self.go()
        self.assertEqual([x[0] for x in log], [self.TOOL], out)
        code, out, log = self.go(FAKE_MCP="second")
        self.assertEqual((code, [x[0] for x in log]), (0, [self.TOOL]), out)
        self.assertIn("No allowed stop has room", out)

    def test_folder_that_allows_no_other_tool_keeps_the_prompt(self):
        self.auto()
        self.levels()  # Claude and the other tool have room.
        code, out, log = self.go()
        self.assertEqual([x[0] for x in log], [self.TOOL], out)
        code, out, log = self.go(FAKE_MCP="a")
        self.assertEqual((code, [x[0] for x in log]), (0, [self.TOOL]), out)
        self.assertIn("No allowed stop has room", out)

    def test_coming_back_uses_the_account_the_run_started_with(self):
        self.auto("a", "second", second={"tool": self.TOOL, "dir": "~/second"})
        for do, launches in (("come back", [self.TOOL, "claude", self.TOOL]), ("come back full", [self.TOOL, "claude"])):
            put_usage(**{"a": 5, self.TOOL: 95, "second": 1})
            code, out, log = self.go(FAKE_DO=do)
            # The list names the second account of the first tool: the way back still leads to the first one, or nowhere.
            self.assertEqual([x[0] for x in log], launches, out)


class FromCodex(Elsewhere, Driven):
    TOOL, OTHER = "codex", "agy"
    ASK = "-next 'task'"


class FromAgy(Elsewhere, Driven):
    TOOL, OTHER = "agy", "codex"
    ASK = "-next 'task'"

    def test_no_server_given_by_the_user_is_passed_once(self):
        self.levels()
        code, out, log = self.go(keys=b"n", args=["--no-server"])
        self.assertEqual(log, [["agy", "--no-server"], self.back(self.ASK)], out)

    def test_server_asked_for_is_kept_and_nothing_hops(self):
        self.levels()
        code, out, log = self.go(args=["--server"])
        self.assertEqual((code, log), (0, [["agy", "--server"]]), out)
        self.assertIn("With --server, limithop cannot follow this session", out)


class Tty(io.StringIO):
    encoding = "utf-8"

    def isatty(self):
        return True

    def fileno(self):
        return 0


class Supervisor(Base):
    REQUEST = {"option": {"kind": "tool", "account": "codex", "model": None, "label": "to codex", "used": 5}, "reason": "full",
               "prompt": "pending ask", "hit": False, "sid": "s1", "cwd": str(WORK), "transcript": "", "model": "claude-fable-5-2"}

    def setUp(self):
        super().setUp()
        self.patch(REGISTRY["codex"], "supervised_args", lambda: [])

    def run_it(self, watches, spawn=None, account="a", args=(), countdown=lambda sec: True, terminate=lambda pid: None, restore=lambda *a: None):
        """supervisor.run with no real process or terminal. Returns (exit code, started commands, output)."""
        started, out = [], Tty()

        def start(path, argv, env, **kw):
            started.append(argv)
            if spawn:
                spawn(len(started), argv, env)
            return 4242
        self.patch(os, "posix_spawnp", start)
        self.patch(supervisor.termios, "tcgetattr", lambda fd: [])
        self.patch(supervisor.termios, "tcsetattr", restore)
        self.patch(supervisor, "_watch", mock.Mock(side_effect=watches))
        self.patch(supervisor, "_terminate", terminate)
        self.patch(supervisor, "_countdown", countdown)
        with mock.patch.object(sys, "stdin", Tty()), mock.patch.object(sys, "stdout", out):
            code = supervisor.run(self.cfg, account, args)
        return code, started, out.getvalue()

    def watch(self, request=None):
        """One real _watch call: the tool stays up for one round and then ends."""
        d = self.supervise()
        if request:
            base.write_json(d / "request.json", request)
        run = base.read_json(d / "run.json")
        # Only for this call: whatever the test does next may start processes of its own.
        with mock.patch.object(os, "waitpid", mock.Mock(side_effect=[(0, 0), (123, 0)])), mock.patch.object(time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code, req = supervisor._watch(self.cfg, d, run, 123)
        return code, req, out.getvalue()

    def limit(self):
        d = self.supervise()
        base.write_json(d / "session.json", {"launch": 1, "sid": "s1", "transcript": transcript(), "cwd": str(WORK), "mode": ""})
        put_usage(a=(40, 50), codex=5)
        self.patch(REGISTRY["claude"], "limit_reached", lambda p: True)
        return d, base.read_json(d / "run.json")

    def test_failed_limit_check_keeps_supervising(self):
        self.patch(supervisor, "_limit_seen", mock.Mock(side_effect=OSError("disk full")))
        self.assertEqual(self.watch()[:2], (0, None))

    def test_account_added_mid_session_is_known(self):
        self.write(accounts={"codex2": {"tool": "codex"}}, auto=["model", "codex2"])
        r = dict(self.REQUEST, option=dict(self.REQUEST["option"], account="codex2"))
        self.assertEqual(self.watch(r)[1], r)
        self.assertIn("codex2", self.cfg["accounts"])

    def write(self, accounts=(), auto=None, **over):
        """The config as edited during the run: accounts are added or redefined, auto replaces the context's stops."""
        c = config(**over)
        c["accounts"].update(accounts)
        if auto:
            c["contexts"]["w"]["auto"] = auto
        base.write_json(base.CONFIG, c)

    def asks(self, account="codex", **over):
        return dict(self.REQUEST, option=dict(self.REQUEST["option"], account=account), **over)

    def refused(self, request):
        self.notes = []
        self.patch(supervisor, "notify", lambda title, body: self.notes.append(title + " " + body))
        code, req, out = self.watch(request)
        self.assertIsNone(req)
        self.assertEqual(out, "")  # nothing is printed over the running tool
        return self.notes

    def test_used_accounts_keep_their_definition(self):
        d, run = self.limit()
        run["used"]["codex"] = "codex"
        before = {n: dict(self.cfg["accounts"][n]) for n in ("a", "codex")}
        self.write(accounts={"a": {"tool": "claude", "dir": "~/.claude-other"}, "codex": {"tool": "codex", "dir": "~/x"}})
        supervisor._limit_seen(self.cfg, d, run)
        self.assertEqual({n: self.cfg["accounts"][n] for n in before}, before)

    def test_target_must_be_what_the_hook_meant(self):
        self.write(accounts={"codex": {"tool": "codex", "dir": "~/new"}})
        self.assertTrue(self.refused(self.asks(target=["codex", base.real("~/old"), ""])))
        self.assertEqual(self.watch(self.asks(target=["codex", base.real("~/new"), ""]))[1]["option"]["account"], "codex")

    def test_redefined_account_of_the_run_is_not_replaced(self):
        d = self.supervise()
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), used={"claude": "a", "codex": "codex"}))
        self.write(accounts={"codex": {"tool": "codex", "dir": "~/new"}})
        base.write_json(d / "request.json", self.asks(target=["codex", base.real("~/new"), ""]))
        self.patch(os, "waitpid", mock.Mock(side_effect=[(0, 0), (123, 0)]))
        self.patch(time, "sleep", lambda s: None)
        self.assertEqual(supervisor._watch(self.cfg, d, base.read_json(d / "run.json"), 123), (0, None))

    def test_a_refusal_says_that_hopping_is_off_until_a_restart(self):
        for request in (self.asks("gone"), self.asks("gone", asked=True)):
            self.assertIn("off until you restart this session", " ".join(self.refused(request)))
        why, stops = mcp._stops(self.cfg, (base.RUNS, {"declined": True}, {}))
        self.assertIn("the config changed", why)
        self.assertIn("the session uses a shared server", why)

    def test_target_of_the_same_tool_is_refused(self):
        self.write(auto=["model", "b"])
        self.assertTrue(self.refused(self.asks("b")))

    def test_target_outside_the_start_context_is_refused(self):
        self.write(auto=["model", "agy"])
        self.assertTrue(self.refused(self.asks()))

    def test_target_outside_the_current_context_is_refused(self):
        strict = {"label": "s", "paths": [str(TMP / "strict")], "accounts": ["a"], "auto": ["model"]}
        self.write(contexts=dict(config()["contexts"], strict=strict))
        self.assertTrue(self.refused(self.asks(cwd=str(TMP / "strict"))))

    def test_model_hop_stays_on_the_account(self):
        r = self.asks("b")
        r["option"]["kind"] = "model"
        self.assertTrue(self.refused(r))

    def test_refused_prompt_is_printed_when_the_run_ends(self):
        def watch(cfg, d, run, child):
            run["unsent"] = ["pending ask"]
            return 0, None
        code, started, out = self.run_it(watch)
        self.assertIn("pending ask", out)

    def test_refused_prompt_is_kept(self):
        self.patch(supervisor, "notify", lambda *a: None)
        d = self.supervise()
        base.write_json(d / "request.json", self.asks("gone"))
        self.patch(os, "waitpid", mock.Mock(side_effect=[(0, 0), (123, 0)]))
        self.patch(time, "sleep", lambda s: None)
        run = base.read_json(d / "run.json")
        supervisor._watch(self.cfg, d, run, 123)
        self.assertEqual(run["unsent"], ["pending ask"])

    def test_request_of_an_earlier_launch_is_ignored(self):
        self.assertEqual(self.watch(self.asks(launch=0))[1], None)
        self.assertEqual(self.watch(self.asks(launch=1))[1]["launch"], 1)

    def test_late_requests_are_removed_before_a_launch(self):
        folders, left = [], []

        def watch(cfg, d, run, child):
            if not folders:
                folders.append(d)
                for n in ("request.json", "asked.json"):
                    base.write_json(d / n, {})
                return 0, dict(self.REQUEST)
            return 0, None

        def spawn(n, argv, env):
            left.append(sorted(p.name for p in Path(env["LIMITHOP_RUN"]).glob("[ra]*ed.json")) + sorted(
                p.name for p in Path(env["LIMITHOP_RUN"]).glob("request.json")))
        self.run_it(watch, spawn)
        self.assertEqual(left, [[], []])

    def test_signal_while_ending_the_session_exits(self):
        for sig in (signal.SIGTERM, signal.SIGHUP):
            self.patch(os, "kill", mock.Mock())
            code, started, out = self.run_it([(0, dict(self.REQUEST)), (0, None)],
                                             terminate=lambda pid: signal.getsignal(sig)(sig, None))
            self.assertEqual((code, len(started)), (128 + sig, 1), out)

    def gone(self, **kw):
        with self.assertRaises(SystemExit) as e:
            self.run_it([(0, dict(self.REQUEST)), (0, None)], lambda n, *a: self.assertEqual(n, 1), **kw)
        self.assertEqual(e.exception.code, 129)

    def test_terminal_gone_after_ending_the_session(self):
        self.gone(restore=mock.Mock(side_effect=termios.error(5, "EIO")))

    def test_terminal_gone_during_the_countdown(self):
        self.gone(countdown=mock.Mock(side_effect=termios.error(5, "EIO")))
        self.gone(countdown=mock.Mock(side_effect=OSError(5, "EIO")))

    def test_countdown_cleanup_keeps_the_exit(self):
        def tcsetattr(fd, when, mode):
            if when == termios.TCSADRAIN:
                raise termios.error(5, "EIO")
        self.patch(termios, "tcgetattr", lambda fd: [0, 0, 0, 0, 0, 0, []])
        self.patch(termios, "tcsetattr", tcsetattr)
        self.patch(supervisor.tty, "setcbreak", lambda fd: None)
        self.patch(select, "select", lambda *a: ([0], [], []))
        self.patch(os, "read", lambda fd, n: b"")
        with mock.patch.object(sys, "stdin", Tty()), mock.patch.object(sys, "stdout", Tty()), self.assertRaises(SystemExit) as e:
            supervisor._countdown(5)
        self.assertEqual(e.exception.code, 129)

    def test_any_hop_error_returns_with_the_prompt(self):
        code, started, out = self.run_it([(0, dict(self.REQUEST)), (0, None)], countdown=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual((code, len(started)), (0, 2), out)
        self.assertEqual(started[1][-6:], self.BACK)
        self.assertIn("boom", out)

    def test_failing_ready_check_returns_with_the_prompt(self):
        self.patch(REGISTRY["codex"], "ready", mock.Mock(side_effect=RuntimeError("boom")))
        code, started, out = self.run_it([(0, dict(self.REQUEST)), (0, None)])
        self.assertEqual((code, len(started)), (0, 2), out)
        self.assertEqual(started[1][-6:], self.BACK)

    def agy_run(self, args=(), account_args=(), watches=((0, None),), account="agy"):
        """(started commands, run.json at each start, output), with an agy that has --no-server."""
        self.cfg["accounts"]["agy"]["args"] = list(account_args)
        self.patch(REGISTRY["agy"], "supervised_args", lambda: ["--no-server"])
        self.patch(supervisor, "notify", lambda *a: None)
        seen = []
        code, started, out = self.run_it(list(watches), lambda n, argv, env: seen.append(base.read_json(Path(env["LIMITHOP_RUN"]) / "run.json")),
                                         account=account, args=list(args))
        return started, seen, out

    def test_server_in_the_account_arguments_turns_hopping_off(self):
        started, seen, out = self.agy_run(account_args=["--server"])
        self.assertNotIn("--no-server", started[0])
        self.assertTrue(seen[0].get("declined"))
        self.assertIn("With --server, limithop cannot follow this session", out)

    def test_hop_into_an_account_that_uses_the_shared_server_says_so(self):
        request = dict(self.REQUEST, option=dict(self.REQUEST["option"], account="agy"))
        started, seen, out = self.agy_run(account_args=["--server"], watches=[(0, request), (0, None)], account="a")
        self.assertNotIn("--no-server", started[1])
        self.assertEqual([bool(x.get("declined")) for x in seen], [False, True])
        self.assertIn("With --server, limithop cannot follow this session", out)

    def test_run_that_cannot_hop_keeps_the_shared_server(self):
        for args in (["--remote-control"], ["--no-server=false"]):
            started, seen, out = self.agy_run(args)
            self.assertEqual(started[0][1:], args)
            self.assertTrue(seen[0].get("declined"), args)

    def test_own_spelling_of_the_flag_is_passed_once(self):
        for arg in ("-no-server", "--no-server=true"):
            started, seen, out = self.agy_run([arg])
            self.assertEqual(started[0][1:], [arg])
            self.assertFalse(seen[0].get("declined"), arg)

    def test_unkept_argument_declines_even_with_auto_switch_off(self):
        self.cfg["auto_switch"] = False
        seen = []
        self.run_it([(0, None)], lambda n, argv, env: seen.append(base.read_json(Path(env["LIMITHOP_RUN"]) / "run.json")), args=["--new-flag"])
        self.assertTrue(seen[0].get("declined"))

    def test_limit_without_a_memo_stays(self):
        d, run = self.limit()
        base.write_json(base.CONFIG, config(handoff_dir="/dev/null/{context}"))
        put_usage(a=(95, 95), codex=5)
        self.patch(supervisor, "notify", lambda *a: None)
        self.assertIsNone(supervisor._limit_seen(self.cfg, d, run))

    def test_limit_with_nowhere_to_go_still_saves_the_memo(self):
        """Codex does not always run a hook at its limit, so nobody else would."""
        for off in (False, True):  # Everything full, or hopping turned off by the user.
            shutil.rmtree(base.STATE_DIR / "handoff", ignore_errors=True)
            d, run = self.limit()
            base.write_json(base.CONFIG, config(auto_switch=not off))
            put_usage(a=(95, 95), codex=5 if off else 95, agy=95)
            notes = []
            self.patch(supervisor, "notify", lambda title, body: notes.append(body))
            self.assertIsNone(supervisor._limit_seen(self.cfg, d, run))
            self.assertEqual(len(list((base.STATE_DIR / "handoff").rglob("*.md"))), 1, off)
            self.assertEqual(notes, ["Handoff memo saved. Run limithop next in that folder."])

    def test_a_limit_is_watched_for_with_hopping_off(self):
        d, run = self.limit()
        seen, self.cfg["auto_switch"] = [], False
        self.patch(supervisor, "_limit_seen", lambda *a: seen.append(1))
        pid = os.posix_spawn("/bin/sleep", ["sleep", "1"], {})
        self.assertEqual(supervisor._watch(self.cfg, d, run, pid), (0, None))
        self.assertEqual(seen, [1])

    def test_refused_hop_does_not_block_the_next_prompt(self):
        put_usage(a=(40, 92), codex=5)
        self.refused(self.asks("gone"))
        self.assertNotIn("decision", self.prompt() or {})

    def test_same_home_written_differently_is_not_a_change(self):
        meant = core.ident(base.load(), "codex", {})
        for d in ("~/.codex", "~/.codex/"):
            self.write(accounts={"codex": {"tool": "codex", "dir": d}})
            self.assertEqual(self.watch(self.asks(target=meant))[1]["option"]["account"], "codex", d)

    def test_hook_resolves_homes_like_the_supervisor(self):
        seen = []
        self.patch(os, "environ", dict(os.environ, CODEX_HOME=str(TMP / "codex-run")))
        self.run_it([(0, None)], lambda n, argv, env: seen.append(base.read_json(Path(env["LIMITHOP_RUN"]) / "run.json")))
        d = self.supervise()
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), homes=seen[0]["homes"]))
        os.environ["CODEX_HOME"] = str(TMP / "codex-hook")  # not the same environment
        put_usage(a=(95, 95), codex=5)
        self.prompt()
        meant = base.read_json(d / "request.json")["target"]
        os.environ["CODEX_HOME"] = str(TMP / "codex-run")
        self.assertEqual(meant, core.ident(self.cfg, "codex"))

    def ended_by_signal(self, request):
        self.patch(os, "kill", mock.Mock())
        code, started, out = self.run_it([(0, request), (0, None)], restore=lambda *a: print("RESTORED"),
                                         terminate=lambda pid: signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None))
        self.assertEqual((code, len(started)), (143, 1), out)
        self.assertLess(out.index("RESTORED"), out.index(supervisor.RESET))
        self.assertLess(out.index(supervisor.RESET), out.index("pending ask"))

    def test_signal_exit_restores_the_terminal_before_printing(self):
        self.ended_by_signal(dict(self.REQUEST))

    def test_signal_exit_prints_the_text_of_a_chat_hop(self):
        self.ended_by_signal(dict(self.REQUEST, asked=True))

    def signal_before_the_hop(self, seconds):
        """A SIGHUP the tool stays up through, then a hop request seconds later."""
        self.patch(os, "kill", mock.Mock())
        calls, now = [], [1_000_000.0]
        self.patch(time, "time", lambda: now[0])

        def watch(*a):
            calls.append(1)
            if len(calls) > 1:
                return 0, None
            signal.getsignal(signal.SIGHUP)(signal.SIGHUP, None)
            now[0] += seconds
            return 0, dict(self.REQUEST)
        code, started, out = self.run_it(watch)
        return code, len(started), out

    def test_signal_survived_earlier_does_not_end_a_later_hop(self):
        code, started, out = self.signal_before_the_hop(31)
        self.assertEqual((code, started), (0, 2), out)

    def test_signal_just_before_a_hop_still_counts(self):
        code, started, out = self.signal_before_the_hop(29)
        self.assertEqual((code, started), (128 + signal.SIGHUP, 1), out)

    def test_slow_start_still_counts_as_ended_right_away(self):
        now = [1_000_000.0]
        self.patch(time, "time", lambda: now[0])

        def spawn(n, argv, env):
            now[0] += 60  # codex --help, a login
        code, started, out = self.run_it([(0, dict(self.REQUEST)), (1, None), (0, None)], spawn)
        self.assertEqual((code, len(started)), (0, 3), out)
        self.assertEqual(started[2][-6:], self.BACK)

    def test_limit_without_a_memo_takes_another_model(self):
        d, run = self.limit()
        self.write(auto=["codex", "model"], handoff_dir="/dev/null/{context}")
        self.patch(supervisor, "mark_blocked", lambda *a: None)  # only one model is used up
        self.assertEqual(supervisor._limit_seen(self.cfg, d, run)["option"]["kind"], "model")

    def test_unknown_account_leaves_the_session_alone(self):
        self.assertIn("gone", " ".join(self.refused(self.asks("gone"))))

    def test_auto_switch_off_mid_session(self):
        d, run = self.limit()
        base.write_json(base.CONFIG, config(auto_switch=False))
        self.assertIsNone(supervisor._limit_seen(self.cfg, d, run))

    def test_broken_config_keeps_the_old_one(self):
        d, run = self.limit()
        base.CONFIG.write_text("{broken")
        self.assertIsNotNone(supervisor._limit_seen(self.cfg, d, run))
        self.assertIn("codex", self.cfg["accounts"])

    BACK = ["--resume", "s1", "--model", "claude-fable-5-2", "--", "pending ask"]

    def test_any_memo_error_returns_with_the_prompt(self):
        self.patch(supervisor, "write_handoff", mock.Mock(side_effect=UnicodeEncodeError("utf-8", "\udcff", 0, 1, "x")))
        code, started, out = self.run_it([(0, dict(self.REQUEST)), (0, None)])
        self.assertEqual((code, len(started)), (0, 2), out)
        self.assertEqual(started[1][-6:], self.BACK)

    def test_any_start_error_returns_with_the_prompt(self):
        def spawn(n, argv, env):
            if n == 2:
                raise ValueError("embedded null byte")
        code, started, out = self.run_it([(0, dict(self.REQUEST)), (0, None)], spawn)
        self.assertEqual((code, len(started)), (0, 3), out)
        self.assertEqual(started[2][-6:], self.BACK)
        self.assertIn("pending ask", out)

    def test_run_records_its_pid(self):
        seen = []
        self.run_it([(0, None)], lambda n, argv, env: seen.append(base.read_json(Path(env["LIMITHOP_RUN"]) / "run.json")))
        self.assertEqual(seen[0]["pid"], os.getpid())

    def test_no_run_folder_starts_the_tool_anyway(self):
        (TMP / "s/file").write_text("")
        self.patch(supervisor, "RUNS", TMP / "s/file/runs")
        execvpe = mock.Mock(side_effect=SystemExit(7))
        self.patch(os, "execvpe", execvpe)
        with self.assertRaises(SystemExit) as e:
            self.run_it([])
        self.assertEqual(e.exception.code, 7)
        self.assertTrue(execvpe.called)

    def test_run_records_failing_to_save_do_not_matter(self):
        self.patch(supervisor, "write_json", mock.Mock(side_effect=OSError("disk full")))
        code, started, out = self.run_it([(0, None)])
        self.assertEqual((code, len(started)), (0, 1))

    def test_profile_sharing_failure_does_not_stop_the_start(self):
        self.patch(REGISTRY["claude"], "share", mock.Mock(side_effect=OSError("read-only")))
        with contextlib.redirect_stdout(io.StringIO()):
            REGISTRY["claude"].prepare({"tool": "claude"})
            self.patch(subprocess, "run", lambda *a, **kw: None)
            self.assertRaises(base.ConfigError, REGISTRY["claude"].prepare, {"tool": "claude", "email": "x@example.invalid"})


class HookFailures(Base):
    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", ""])
        p.wait()
        return p.pid

    def with_pid(self, d, pid):
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), pid=pid))

    def test_dead_supervisor_does_not_swallow_the_prompt(self):
        d = self.supervise()
        self.with_pid(d, self.dead_pid())
        put_usage(a=(40, 92), codex=5)
        self.assertNotIn("decision", self.prompt() or {})
        self.assertFalse((d / "request.json").exists())

    def test_supervisor_of_another_user_counts_as_alive(self):
        d = self.supervise()
        self.with_pid(d, 1)
        self.patch(os, "kill", mock.Mock(side_effect=PermissionError))
        put_usage(a=(40, 92), codex=5)
        self.assertEqual(self.prompt()["decision"], "block")

    def test_mcp_ignores_a_dead_supervisor(self):
        d = self.supervise()
        base.write_json(d / "child.json", {"launch": 1, "pid": 1})
        base.write_json(d / "session.json", {"launch": 1, "sid": "s1"})
        self.assertIsNotNone(mcp._run())
        self.with_pid(d, self.dead_pid())
        self.assertIsNone(mcp._run())

    def no_memo(self):
        (TMP / "s/file").write_text("")
        base.write_json(base.CONFIG, config(handoff_dir=str(TMP / "s/file/{context}")))
        self.notes = []
        self.patch(hook, "notify", lambda title, body: self.notes.append(body))
        put_usage(a=(40, 92), codex=5)

    def test_warns_without_a_memo(self):
        self.no_memo()
        msg = self.prompt()["systemMessage"]
        self.assertNotIn("memo saved", msg)
        self.assertIn("92%", msg)
        self.assertNotIn("handoff", base.read_json(core.session_file("claude", "s1")))

    def test_only_model_hops_without_a_memo(self):
        self.no_memo()
        d = self.supervise()
        put_usage(a=(95, 95), codex=5)  # only another tool has room, and it needs the memo
        self.assertNotIn("decision", self.prompt())
        self.assertFalse((d / "request.json").exists())
        put_usage(a=(40, 92), codex=5)
        self.assertEqual(self.prompt()["decision"], "block")
        self.assertEqual(base.read_json(d / "request.json")["option"]["kind"], "model")

    def test_chat_hop_without_a_memo_stays(self):
        self.no_memo()
        d = self.supervise()
        opt = {"kind": "tool", "account": "codex", "model": None, "label": "codex", "used": 5}
        base.write_json(d / "asked.json", {"launch": 1, "option": opt, "prompt": "go on"})
        hook.handle("claude", {"hook_event_name": "Stop", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript()})
        self.assertFalse((d / "request.json").exists())
        self.assertEqual(len(self.notes), 1)

    def test_request_names_the_launch_and_the_target(self):
        d = self.supervise()
        put_usage(a=(95, 95), codex=5)
        self.prompt()
        r = base.read_json(d / "request.json")
        self.assertEqual((r["launch"], r["target"]), (1, ["codex", base.real("~/.codex"), ""]))

    def test_unsaved_session_state_does_not_run_the_prompt_twice(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        real = hook.write_json

        def write(path, data, *a):
            if Path(path).parent == base.SESSIONS:
                raise OSError("disk full")
            real(path, data, *a)
        self.patch(hook, "write_json", write)
        self.assertEqual(self.prompt()["decision"], "block")
        self.assertTrue((d / "request.json").exists())

    def test_removed_account_never_breaks_the_hook(self):
        d = self.supervise()
        put_usage(a=(95, 95), codex=5)
        base.write_json(d / "run.json", dict(base.read_json(d / "run.json"), account="gone", used={"claude": "gone"}))
        self.assertNotIn("decision", self.prompt() or {})

    def test_limit_without_a_memo(self):
        self.no_memo()
        hook.handle("claude", {"hook_event_name": "StopFailure", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript(),
                               "error": "rate_limit", "last_assistant_message": "You've hit your weekly limit"})
        self.assertEqual(len(self.notes), 1)
        self.assertNotIn("saved", self.notes[0])

    def test_codex_help_that_does_not_answer_is_reported(self):
        run = mock.Mock(side_effect=subprocess.TimeoutExpired("codex", 30))
        self.patch(subprocess, "run", run)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(REGISTRY["codex"].supervised_args(), [])
        self.assertEqual(run.call_args[1]["timeout"], 30)
        self.assertIn("Could not check codex", out.getvalue())
        self.assertIn("may not be able to hop", out.getvalue())

    def test_codex_help_that_fails_or_says_nothing_is_reported(self):
        for code, text in ((1, ""), (1, "error: --no-daemon"), (0, ""), (0, " \n")):
            self.patch(subprocess, "run", mock.Mock(return_value=subprocess.CompletedProcess([], code, stdout=text)))
            with self.subTest(code=code, text=text), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(REGISTRY["codex"].supervised_args(), [])
                self.assertIn("may not be able to hop", out.getvalue())
        self.patch(subprocess, "run", mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout="Usage: codex")))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(REGISTRY["codex"].supervised_args(), [])  # An older codex: nothing to report.
        self.assertEqual(out.getvalue(), "")

    def test_refresh_failure_does_not_drop_the_warning(self):
        self.patch(hook, "refresh_later", mock.Mock(side_effect=OSError("no processes")))
        put_usage(a=(40, 92), codex=5)
        self.assertIn("systemMessage", self.prompt())

    def test_huge_prompt_stays(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        self.assertNotIn("decision", self.prompt("가" * 40_000) or {})
        self.assertFalse((d / "request.json").exists())

    def test_moved_prompt_can_be_a_command_argument(self):
        d = self.supervise()
        put_usage(a=(40, 92), codex=5)
        self.assertEqual(self.prompt("a\0b\udcffc")["decision"], "block")
        self.assertEqual(base.read_json(d / "request.json")["prompt"], "ab?c")

    def test_write_json_survives_lone_surrogates(self):
        base.write_json(base.STATE_DIR / "x.json", {"k": "a\udcff"})
        self.assertEqual(base.read_json(base.STATE_DIR / "x.json"), {"k": "a\udcff"})


class Usage(Base):
    def rows(self, at, **rows):
        """main=(used, resets) and so on."""
        cache = {"a": {"at": at, "failed": False, "rows": [{"name": n, "used": u, "resets": r, "kind": "model" if n == "Fable" else "main"}
                                                           for n, (u, r) in rows.items()]}}
        return cache

    def at(self, *t):
        return time.mktime((*t, 0, 0, -1))

    def read(self, cache, now):
        with mock.patch.object(time, "time", return_value=now):
            return core.usage("a", cache)

    def test_window_that_reset_since_the_lookup_is_empty(self):
        c = self.rows(self.at(2030, 3, 10, 20, 30, 0), h=(95, "03/10 21:00"), week=(30, "03/15 09:00"), Fable=(99, "soon"))
        u = self.read(c, self.at(2030, 3, 10, 21, 5, 0))
        self.assertEqual((u["main"], u["models"]["Fable"], u["limits"][0]["used"]), (30, 99, 0))
        self.assertEqual(c["a"]["rows"][0]["used"], 95)
        self.assertEqual(self.read(c, self.at(2030, 3, 10, 20, 50, 0))["main"], 95)

    def test_reset_after_new_year(self):
        c = self.rows(self.at(2030, 12, 31, 23, 30, 0), h=(95, "01/01 00:00"))
        self.assertEqual(self.read(c, self.at(2030, 12, 31, 23, 59, 0))["main"], 95)
        self.assertEqual(self.read(c, self.at(2031, 1, 1, 0, 10, 0))["main"], 0)

    def refreshed(self, before, after):
        row = lambda n, u: {"name": n, "used": u, "resets": "", "kind": "model" if n == "Fable" else "main"}
        base.write_json(base.CACHE, {"a": {"at": 0, "failed": False, "rows": [row(*x) for x in before]}} if before else {})
        for t in REGISTRY.values():
            self.patch(t, "usage", lambda acc: [])
        self.patch(REGISTRY["claude"], "usage", lambda acc: [row(*x) for x in after])
        core.refresh(self.cfg)

    def test_reset_seen_by_a_lookup_unblocks(self):
        core.mark_blocked("a", "", "")
        self.refreshed([("5h", 100), ("week", 40)], [("5h", 2), ("week", 41)])
        self.assertFalse(core.is_blocked("a"))

    def test_weekly_limit_stays_blocked(self):
        core.mark_blocked("a", "", "")
        self.refreshed([("5h", 90), ("week", 100)], [("5h", 0), ("week", 100)])
        self.assertTrue(core.is_blocked("a"))

    def test_model_block_is_dropped_by_its_own_level(self):
        core.mark_blocked("a", "claude-fable-5-2", "You've hit your Fable limit")
        self.refreshed([("week", 30), ("Fable", 100)], [("week", 30), ("Fable", 100)])
        self.assertTrue(core.is_blocked("a", "claude-fable-5-2"))
        self.refreshed([("week", 30), ("Fable", 100)], [("week", 30), ("Fable", 0)])
        self.assertFalse(core.is_blocked("a", "claude-fable-5-2"))

    def test_block_stays_without_earlier_numbers(self):
        core.mark_blocked("a", "", "")
        self.refreshed([], [("5h", 2)])
        self.assertTrue(core.is_blocked("a"))

    def test_unknown_overall_usage_is_not_empty(self):
        put_usage(a=(95, 95), codex=5)
        c = base.read_json(base.CACHE)
        c["codex"]["rows"][0]["kind"] = "info"
        c["a"]["rows"][0]["kind"] = "info"
        c["a"]["rows"][1]["used"] = 10
        base.write_json(base.CACHE, c)
        self.assertIsNone(core.usage("codex")["main"])
        self.assertEqual(list(core.stops(self.cfg, "w", "a", "claude-fable-5-2", {"claude": "a"})), [])
        self.assertEqual([o["account"] for o in core.manual_options(self.cfg, "w", "a", "fable")], [])
        ev = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1", "cwd": str(WORK), "transcript_path": transcript()}
        self.assertIsNone(hook.handle("claude", ev))
        self.assertIsNone(self.prompt())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["menubar"]), 0)
        self.assertEqual(out.getvalue().split("|")[0].split()[0], "-")

    def test_credit_block_stays(self):
        core.mark_blocked("a", "", "")
        self.refreshed([("5h", 40), ("week", 30)], [("5h", 2), ("week", 30)])
        self.assertTrue(core.is_blocked("a"))

    def accounts_after_codex(self, used, accounts=None, context=None):
        put_usage(a=1, b=1, codex=95)
        self.cfg["contexts"]["w"].update(auto=["a"], **(context or {}))
        return [o["account"] for o in core.stops(self.cfg, "w", "codex", "gpt", used)]

    def test_removed_or_disallowed_account_of_the_run_is_not_replaced(self):
        self.assertEqual(self.accounts_after_codex({"claude": "b", "codex": "codex"}), ["b"])
        self.assertEqual(self.accounts_after_codex({"claude": "gone", "codex": "codex"}), [])
        self.assertEqual(self.accounts_after_codex({"claude": "b", "codex": "codex"}, context={"accounts": ["a"]}), [])

    def test_context_without_accounts_restricts_nothing(self):
        self.assertEqual(self.accounts_after_codex({"claude": "b", "codex": "codex"}, context={"accounts": []}), ["b"])
        self.assertEqual(self.accounts_after_codex({"claude": "gone", "codex": "codex"}, context={"accounts": []}), [])

    def test_menubar_takes_a_null_email(self):
        base.write_json(base.CONFIG, config(accounts=dict(config()["accounts"], a={"tool": "claude", "email": None})))
        self.patch(core, "refresh", lambda *a: {})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["menubar"]), 0)

    def test_menubar_rows_agree_with_the_title(self):
        base.write_json(base.CACHE, {"_at": time.time(), "a": {"at": time.time() - 600, "failed": False, "rows": [
            {"name": "5h", "used": 95, "resets": time.strftime("%m/%d %H:%M", time.localtime(time.time() - 120)), "kind": "main"}]}})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["menubar"])
        self.assertRegex(out.getvalue(), r"5h [^\n]* 0%  ~")

    def test_reset_dates_of_another_year(self):
        r = REGISTRY["claude"]._reset
        self.assertEqual((r("Jan 1, 2031 at 9am"), r("Jan 1, 2031 at 9:30pm"), r("Mar 10 at 9pm")),
                         ("01/01 09:00", "01/01 21:30", "03/10 21:00"))


class BadConfig(Base):
    def test_wrong_types_are_config_errors(self):
        ctx = config()["contexts"]["w"]
        bad = [{"accounts": {"a": "claude"}}, {"contexts": []}, {"contexts": {"w": []}}, {"contexts": {"w": dict(ctx, paths="~/work")}},
               {"contexts": {"w": dict(ctx, accounts="a")}}, {"contexts": {"w": dict(ctx, auto=[1])}}, {"warn": "80"}, {"switch": None},
               {"countdown": "10"}, {"countdown": True}, {"fallback_model": "opus"}]
        for over in bad:
            with self.subTest(over=over), self.assertRaises(base.ConfigError):
                base.validate(config(**over))
        self.assertRaises(base.ConfigError, base.validate, [1])
        base.validate(config(warn=80.5, countdown=0, fallback_model={}))

    def test_values_that_loaded_before_still_load(self):
        cfg = base.validate(config(countdown=-1, fallback_model=None))
        self.assertEqual((cfg["countdown"], cfg["fallback_model"]), (0, {}))
        base.validate(config(accounts=dict(config()["accounts"], a={"tool": "claude", "dir": None, "email": None})))

    def test_switch_words_and_a_null_folder_still_load(self):
        for value, want in ((None, False), ("", False), (0, False), (1, True), ("off", False), ("ON", True), ("false", False), (True, True)):
            self.assertIs(base.validate(config(auto_switch=value))["auto_switch"], want, value)
        self.assertEqual(base.validate(config(handoff_dir=None))["handoff_dir"], base.DEFAULTS["handoff_dir"])

    def test_wrong_account_values_are_config_errors(self):
        for over in ({"auto_switch": "maybe"}, {"auto_switch": 2}, {"handoff_dir": 1}, {"accounts": {"a": {"tool": "claude", "args": "-x"}}},
                     {"accounts": {"a": {"tool": "claude", "args": [1]}}}, {"accounts": {"a": {"tool": "claude", "dir": 1}}},
                     {"accounts": {"a": {"tool": "claude", "email": ["x"]}}}):
            with self.subTest(over=over), self.assertRaises(base.ConfigError):
                base.validate(config(contexts={}, **over))

    def test_language_with_a_config_that_is_not_an_object(self):
        from limithop import i18n
        base.CONFIG.write_text("[1]")
        with mock.patch.dict(os.environ, {"LIMITHOP_LANG": "", "LC_ALL": "C"}):
            self.assertEqual(i18n.language(), "en")

    def test_hint_names_the_tool_of_the_entry(self):
        code, err, execvpe = self.cli_run(config(warn="x", accounts={"z": {"tool": "codex", "args": 1}}), "z")
        self.assertEqual(code, 2)
        self.assertIn("command codex", err)

    def cli_run(self, raw, *args):
        """(exit code or None when a tool was started, stderr, execvpe)"""
        base.CONFIG.write_text(raw if isinstance(raw, str) else json.dumps(raw))
        execvpe = mock.Mock(side_effect=SystemExit(None))
        self.patch(os, "execvpe", execvpe)
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            try:
                code = cli.main(["run", *args])
            except SystemExit as e:
                code = e.code
        return code, err.getvalue(), execvpe

    def test_broken_config_still_starts_the_same_login(self):
        code, err, execvpe = self.cli_run(config(warn="x"), "b", "--verbose")
        self.assertIsNone(code, err)
        argv, env = execvpe.call_args[0][1], execvpe.call_args[0][2]
        self.assertEqual(argv[1:], ["--verbose"])
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(TMP / "home/.claude-b"))
        self.assertIn("warn", err)

    def test_unsound_entry_or_broken_json_does_not_start(self):
        entries = ({"tool": "claude", "dir": 1}, {"tool": "claude", "args": "-x"}, {"tool": "claude", "email": 1}, {"tool": "x"}, "claude",
                   {"tool": "claude", "email": "x@example.invalid"})
        self.patch(subprocess, "run", lambda *a, **kw: None)  # the login attempt
        for raw in [config(warn="x", accounts={"a": e}) for e in entries] + ["{broken", "[1]"]:
            with self.subTest(raw=raw):
                code, err, execvpe = self.cli_run(raw, "a")
                self.assertEqual((code, execvpe.called), (2, False), err)
                self.assertIn("command claude", err)


class Open(Base):
    FOLDER = str(WORK / 'my 프로젝트 "x" it\'s')

    def setUp(self):
        super().setUp()
        self.patch(launch, "invocation", lambda: ["/opt/my apps/limithop"])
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
            fresh_executable(self.bindir / n, '#!/bin/sh\nprintf "<%s>\\n" "$PYTHONPATH" "${PYTHONDONTWRITEBYTECODE-unset}" "$@"\n')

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
        fresh_executable(self.bindir / "claude", '#!/bin/sh\nexec /usr/bin/env\n')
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
        # ~/.local/bin off PATH must not look like a step to do first.
        self.assertIn("is not on your PATH. That is fine once", r.stdout)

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

    def test_a_compiled_file_that_is_not_code_is_replaced(self):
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
            for pattern in ("limithop/cli.*.pyc", "limithop/hook.*.pyc"):
                with self.subTest(py=py, file=pattern):
                    pyc = next(cache.rglob(pattern))
                    whole = pyc.read_bytes()
                    pyc.write_bytes(whole[:16] + b"N" + whole[17:])  # Behind a good header: now it reads as None.
                    hook_works()
                    hook_works()
                    self.assertEqual(pyc.stat().st_size, len(whole))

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
        self.check("shell-init", out="/bin/limithop run a")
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
        fresh_executable(copy / "py", '#!/bin/sh\necho picked >&2\nexec %s "$@"\n' % shlex.quote(sys.executable))
        (copy / ".python").write_text("%s\n" % (copy / "py"))
        r = self.lh("--version", py="", exe=copy / "bin/limithop")
        self.assertEqual((r.returncode, r.stderr), (0, "picked\n"))
        self.assertEqual(list(copy.rglob("__pycache__")), [])


class Installed(Base):
    """A package install (uv, pipx, pip): its console script follows PYTHONPATH, so nothing registered may go through it."""
    VENV, HOME = TMP / "installed venv", TMP / "installed home"
    PYTHONS, frameworks, planted_launcher = Startup.PYTHONS, Startup.frameworks, Startup.planted_launcher
    BOOT = "import sys; from limithop.boot import start; sys.exit(start())"  # Hooks: -m would load runpy at every start.

    def start(self, python):
        ask = "import sys, sysconfig; sys.exit(not (sys.platform == 'darwin' and sysconfig.get_config_var('PYTHONFRAMEWORK')))"
        framework = not subprocess.run([python, "-I", "-c", ask], timeout=60).returncode
        drop = ["/usr/bin/env", "-u", "PYTHONEXECUTABLE", "-u", "__PYVENV_LAUNCHER__"] if framework else []
        return drop + [python, "-I", "-B", "-X", "utf8"]

    def setUp(self):
        super().setUp()
        put_usage(a=(10, 10), b=0, codex=5, agy=5)
        self.project, self.mark = TMP / "project", TMP / "marker-ran"
        for d in (self.project, self.VENV, self.HOME, TMP / "installed bin"):
            shutil.rmtree(d, ignore_errors=True)
        with contextlib.suppress(FileNotFoundError):
            self.mark.unlink()
        for n in Startup.MARKERS:
            (self.project / n).parent.mkdir(parents=True, exist_ok=True)
            (self.project / n).write_text("open(%r, 'a').write(__name__ + '\\n')\n" % str(self.mark))
        self.HOME.mkdir()
        self.log = TMP / "tool-log"
        self.log.write_text("")
        (TMP / "installed bin").mkdir()
        for n in ("claude", "codex", "agy"):
            f = TMP / "installed bin" / n
            fresh_executable(f, '#!/bin/sh\n{ echo "== %s"; printf "%%s\\n" "$@"; } >> %s\n' % (n, shlex.quote(str(self.log))))

    def env(self, **extra):
        e = dict(os.environ, HOME=str(self.HOME), PATH="%s:/usr/bin:/bin" % (TMP / "installed bin"))
        e.pop("PYTHONPATH", None)
        return dict(e, **extra)

    def install(self, py=sys.executable, packages=None):
        """A virtualenv with a copy of the package and a script like the generated one. Returns (python, script, package folder)."""
        subprocess.run([py, "-m", "venv", "--without-pip", str(self.VENV)], check=True, timeout=120)
        python = str(self.VENV / "bin/python")
        site = packages or next(self.VENV.glob("lib/python*/site-packages"))
        shutil.rmtree(site / "limithop", ignore_errors=True)
        shutil.copytree(ROOT / "src/limithop", site / "limithop", ignore=shutil.ignore_patterns("__pycache__", ".*"))
        script = self.VENV / "bin/limithop"
        script.write_text("import sys\nfrom limithop.cli import main\nsys.exit(main())\n")
        return python, str(script), site

    def run_(self, argv, **kw):
        kw.setdefault("env", self.env())
        return subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=str(self.project), **dict({"input": ""}, **kw))

    def hooks(self):
        data = json.loads((self.HOME / ".claude/settings.json").read_text())
        return {ev: [h["command"] for g in groups for h in g["hooks"]] for ev, groups in data["hooks"].items()}

    def test_another_name_of_the_same_python_is_not_a_change(self):
        """uv starts limithop with bin/python after an install and with bin/python3 after an upgrade."""
        python, script, _ = self.install()
        files = [self.HOME / x for x in (".claude/settings.json", ".codex/hooks.json", ".gemini/config/hooks.json")]
        self.assertEqual(self.run_([python, script, "init", "--yes"]).returncode, 0)
        before = [f.read_text() for f in files]
        self.assertIn(python + " -I", before[0].replace("'", ""))
        event = {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(self.project), "transcript_path": "", "source": "startup"}
        codex = json.loads(before[1])["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertEqual(self.run_(["/bin/sh", "-c", codex], input=json.dumps(event)).returncode, 0)
        out = self.run_([python + "3", script, "doctor"]).stdout
        self.assertEqual([x for x in out.splitlines() if x.startswith("FAIL hook")], [], out)
        self.assertIn("Codex hooks: have run", out)
        self.run_([python + "3", script, "init", "--yes"])
        self.assertEqual([f.read_text() for f in files], before)  # Codex would ask for trust again.

    def test_a_codex_session_with_the_former_command_does_not_count_for_rewritten_hooks(self):
        """It keeps running the hooks it read at its start, also after init wrote others that Codex does not trust yet."""
        python, script, _ = self.install()
        self.run_([python, script, "init", "--yes"])
        path = self.HOME / ".codex/hooks.json"
        former = json.loads(path.read_text())
        command = former["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        del former["hooks"]["Stop"]
        path.write_text(json.dumps(former))
        self.run_([python + "3", script, "init", "--yes"])
        self.assertNotIn(json.dumps(command), path.read_text())
        event = {"hook_event_name": "SessionStart", "session_id": "s1", "cwd": str(self.project), "transcript_path": "", "source": "startup"}
        self.assertEqual(self.run_(["/bin/sh", "-c", command], input=json.dumps(event)).returncode, 0)
        self.assertIn("Codex hooks: not since they were last written", self.run_([python + "3", script, "doctor"]).stdout)

    def test_another_python_is_a_change(self):
        a, link, other = TMP / "py a/bin", TMP / "py a/bin/python3", TMP / "py b/bin"
        for d in (a, other):
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True)
            (d / "python").write_text("")
        link.symlink_to("python")
        (a / "python3.9").write_text("")
        cmd = lambda p, tail="-I -c x hook codex": "%s %s" % (shlex.quote(str(p)), tail)
        self.assertTrue(install.same(cmd(a / "python"), cmd(link)))
        for x in (cmd(a / "python3.9"), cmd(other / "python"), cmd(link, "-c x hook codex"), cmd(link, "-I -c y hook codex"), "script", "'", None,
                  cmd(link).replace(" -I", "\n-I"), cmd(link).replace("'", '"'), cmd(str(link) + "\0")):
            self.assertFalse(install.same(cmd(a / "python"), x), x)

    def hostile(self):
        return ({}, {"PYTHONPATH": "/x:"}, {"PYTHONPATH": str(self.project)}, {"PYTHONHOME": str(self.project)})

    def check_command(self, argv, **kw):
        for extra in self.hostile():
            with self.subTest(command=argv if isinstance(argv, str) else argv[-2:], variables=extra):
                with contextlib.suppress(FileNotFoundError):
                    self.mark.unlink()
                r = self.run_(["sh", "-c", argv] if isinstance(argv, str) else argv, env=self.env(**extra), **kw)
                self.assertFalse(self.mark.exists(), self.mark.exists() and self.mark.read_text())
                self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_hooks_replace_the_old_form_and_start_isolated(self):
        for py in Startup.PYTHONS:
            with self.subTest(py=py):
                shutil.rmtree(self.VENV, ignore_errors=True)
                shutil.rmtree(self.HOME / ".claude", ignore_errors=True)
                python, script, _ = self.install(py)
                old = '"%s" hook claude' % script  # What earlier versions wrote for a package install.
                (self.HOME / ".claude").mkdir()
                (self.HOME / ".claude/settings.json").write_text(json.dumps(
                    {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}, {"hooks": [{"type": "command", "command": old}]}]}}))
                self.assertIn("FAIL hook", self.run_([python, script, "doctor"]).stdout)
                r = self.run_([python, script, "init", "--yes"])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.run_([python, script, "init", "--yes"])
                want = " ".join(map(shlex.quote, [*self.start(python), "-c", self.BOOT, "hook", "claude"]))
                self.assertEqual(self.hooks()["Stop"], ["other", want])
                self.assertEqual(self.hooks()["SessionStart"], [want])
                self.assertNotIn("FAIL hook", self.run_([python, script, "doctor"]).stdout)
                self.check_command(want, input=json.dumps({"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(self.project)}))
                self.run_([python, script, "uninstall"])
                self.assertEqual(self.hooks(), {"Stop": ["other"]})

    def test_the_command_survives_a_replaced_environment(self):
        python, script, _ = self.install()
        self.run_([python, script, "init", "--yes"])
        command = self.hooks()["Stop"][0]
        shutil.rmtree(self.VENV)  # An upgrade may build the environment anew in the same place.
        self.install()
        self.check_command(command, input="{}")

    def test_mcp_menu_bar_and_new_sessions(self):
        python, script, _ = self.install()
        start = [*self.start(python), "-m", "limithop"]
        r = self.run_([python, script, "mcp", "install"])
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = {c.split("\n")[0]: c.split("\n")[1:-1] for c in self.log.read_text().split("== ")[1:] if "\nadd\n" in c}
        for tool, args in calls.items():
            self.assertEqual(args[args.index("--") + 1:], start + ["mcp"], tool)
        self.assertEqual(sorted(calls), ["agy", "claude", "codex"])
        self.check_command(start + ["mcp"], input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n")

        line = next(l for l in self.run_([python, script, "menubar"]).stdout.splitlines() if "=\"config\"" in l)
        words = shlex.split(line.split(" | ")[1])
        self.assertEqual(words[:len(start)], ["bash=" + start[0]] + ["param%d=%s" % x for x in enumerate(start[1:], 1)])

        code = ("import json; from limithop import base, launch; "
                "print(json.dumps(launch.commands(dict(base.DEFAULTS, launchers={'x': '{cmd}'}), 'x', 'a', '/w')))")
        line = json.loads(self.run_([python, "-I", "-c", code]).stdout)[0]
        self.assertEqual(shlex.split(shlex.split(line)[0]), ["cd", "/w", "&&", *start, "run", "a"])

    def test_a_package_outside_site_packages_is_started_by_its_folder(self):
        """pip --user and --target: isolated Python would not find the package by itself."""
        target = TMP / "installed bin/a target"
        target.mkdir()
        python, script, _ = self.install(packages=target)
        r = self.run_([python, script, "init", "--yes"], env=self.env(PYTHONPATH=str(target)))
        self.assertEqual(r.returncode, 0, r.stderr)
        command = self.hooks()["Stop"][0]
        words = shlex.split(command)
        self.assertEqual(words[:-4] + words[-3:], [*self.start(python), "-c", str(target), "hook", "claude"])
        self.check_command(command, input="{}")
        self.assertNotIn("FAIL hook", self.run_([python, script, "doctor"], env=self.env(PYTHONPATH=str(target))).stdout)

    def test_launcher_variables_cannot_redirect_an_installed_framework_python(self):
        found = self.frameworks()
        if not found:
            self.skipTest("no macOS framework Python here")
        for py, version in found.items():
            shutil.rmtree(self.VENV, ignore_errors=True)
            python, script, _ = self.install(py)
            self.run_([python, script, "init", "--yes"])
            self.run_([python, script, "mcp", "install"])
            mcp_argv = self.log.read_text().split("== ")[-1].split("\n")[1:-1]
            value = self.planted_launcher(py, version)
            for argv, text in ((["sh", "-c", self.hooks()["Stop"][0]], "{}"), (mcp_argv[mcp_argv.index("--") + 1:], "")):
                for name in ("PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__"):
                    with self.subTest(py=py, variable=name, command=argv[-1][:20]):
                        with contextlib.suppress(FileNotFoundError):
                            self.mark.unlink()
                        r = self.run_(argv, env=self.env(**{name: value}), input=text)
                        self.untouched()
                        self.assertEqual((r.returncode, r.stderr), (0, ""))

    untouched = Startup.untouched

    def commands(self):
        """Every registered hook command, by tool."""
        claude = self.HOME / ".claude/settings.json"
        codex, agy = self.HOME / ".codex/hooks.json", self.HOME / ".gemini/config/hooks.json"
        out = {}
        for tool, path in (("claude", claude), ("codex", codex)):
            out[tool] = [h["command"] for groups in json.loads(path.read_text())["hooks"].values() for g in groups for h in g["hooks"]]
        out["agy"] = [h["command"] for hs in json.loads(agy.read_text())["limithop"].values() for h in hs]
        return out

    def mcp_argv(self):
        self.log.write_text("")
        added = {c.split("\n")[0]: c.split("\n")[1:-1] for c in self.log_after("mcp", "install").split("== ")[1:] if "\nadd\n" in c}
        self.assertEqual(sorted(added), ["agy", "claude", "codex"])
        argvs = [a[a.index("--") + 1:] for a in added.values()]
        self.assertEqual(argvs, [argvs[0]] * 3)
        return argvs[0]

    def log_after(self, *args):
        r = self.run_([*self.limithop, *args])
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.log.read_text()

    def test_hooks_and_mcp_use_the_cache_and_survive_damage(self):
        for py in Startup.PYTHONS:
            with self.subTest(py=py):
                shutil.rmtree(self.VENV, ignore_errors=True)
                shutil.rmtree(self.HOME / ".local", ignore_errors=True)
                python, script, _ = self.install(py)
                self.limithop = [python, script]
                self.run_([python, script, "init", "--yes"])
                cache = self.HOME / ".local/state/limithop/pycache"
                for argv, text in ((["sh", "-c", self.hooks()["Stop"][0]], "{}"), (self.mcp_argv(), "")):
                    shutil.rmtree(cache, ignore_errors=True)
                    for step in range(3):  # Writes the cache; meets a truncated file; writes it again.
                        r = self.run_(argv, input=text)
                        self.assertEqual((r.returncode, r.stderr), (0, ""), step)
                        if step == 0:
                            pyc = next(cache.rglob("limithop/cli.*.pyc"))
                            pyc.write_bytes(pyc.read_bytes()[:100])
                    self.assertGreater(pyc.stat().st_size, 100)

    def test_quotes_and_dollars_in_the_python_path(self):
        self.VENV = TMP / 'installed venv "q" $HOME it\'s'
        self.addCleanup(shutil.rmtree, self.VENV, True)
        python, script, _ = self.install()
        self.limithop = [python, script]
        for _ in range(2):  # A second init must not add anything.
            self.assertEqual(self.run_([python, script, "init", "--yes"]).returncode, 0)
        commands = self.commands()
        for tool, got in commands.items():
            self.assertEqual(len(got), len(install.EVENTS[tool]), tool)
            self.assertEqual(len(set(got)), 1, tool)
            self.assertIn(python, shlex.split(got[0]))
            self.check_command(got[0], input="{}")
        argv = self.mcp_argv()
        self.assertIn(python, argv)
        self.check_command(argv, input="")
        self.assertNotIn("FAIL hook", self.run_([python, script, "doctor"]).stdout)
        self.run_([python, script, "uninstall"])
        self.assertNotIn("limithop.boot", "".join((self.HOME / p).read_text() for p in (".claude/settings.json", ".codex/hooks.json", ".gemini/config/hooks.json")))

    def test_a_removed_interpreter_does_not_block_and_doctor_says_what_to_do(self):
        python, script, site = self.install()
        self.limithop = [python, script]
        self.run_([python, script, "init", "--yes"])
        self.run_([python, script, "mcp", "install"])
        command = self.hooks()["Stop"][0]
        shutil.rmtree(site / "limithop")  # The interpreter is there, the package is not.
        r = self.run_(["sh", "-c", command], input="{}")
        self.assertNotIn(r.returncode, (0, 2), r.stderr)  # 2 is what would block the tool.
        shutil.rmtree(self.VENV)
        r = self.run_(["sh", "-c", command], input="{}")
        self.assertEqual(r.returncode, 127, r.stderr)
        self.VENV = TMP / "installed venv 2"
        self.addCleanup(shutil.rmtree, self.VENV, True)
        python, script, _ = self.install()
        out = self.run_([python, script, "doctor"]).stdout
        line = next(l for l in out.splitlines() if l.startswith("FAIL hook"))
        self.assertIn("run limithop init again", line)
        self.assertIn("limithop mcp install", line)
        self.run_([python, script, "init", "--yes"])
        self.assertNotIn("FAIL hook", self.run_([python, script, "doctor"]).stdout)

    SHELLS = [c for c in (["zsh", "-f", "-c"], ["bash", "--norc", "--noprofile", "-c"], ["sh", "-c"], ["dash", "-c"]) if shutil.which(c[0])]
    LINE = 'eval "$(PYTHONPATH= limithop shell-init)"'  # As documented.

    def shell_setup(self):
        """A package install with its console script on PATH, and a claude that shows what it got."""
        python, script, _ = self.install()
        fresh_executable(TMP / "installed bin/limithop", '#!/bin/sh\nexec %s %s "$@"\n' % (shlex.quote(python), shlex.quote(script)))
        fresh_executable(TMP / "installed bin/claude", '#!/bin/sh\nprintf "<%s>\\n" "$PYTHONPATH" "$@"\nexit 7\n')

    def test_shell_commands_of_a_package_do_not_go_through_the_console_script(self):
        self.shell_setup()
        args = ["", "a b", '"', "it's", "$(x)", "-c", "--"]
        call = "a %s; echo rc=$?; limithop --version; echo rc=$?; limithop nope 2>/dev/null; echo rc=$?" % " ".join(map(shlex.quote, args))
        for shell in self.SHELLS:
            for extra, later in (({"PYTHONPATH": "/x:"}, ""), ({"PYTHONPATH": str(self.project)}, ""),
                                 ({}, "export PYTHONHOME=%s; " % shlex.quote(str(self.project)))):
                with self.subTest(shell=shell[0], variables=extra or later):
                    with contextlib.suppress(FileNotFoundError):
                        self.mark.unlink()
                    r = self.run_([*shell, "%s; %s%s" % (self.LINE, later, call)], env=self.env(**extra))
                    self.assertFalse(self.mark.exists(), self.mark.exists() and self.mark.read_text())
                    want = ["<%s>" % extra.get("PYTHONPATH", ""), *("<%s>" % a for a in args), "rc=7", cli.__version__, "rc=0", "rc=2"]
                    self.assertEqual((r.stdout.splitlines(), r.stderr), (want, ""))

    def test_reading_the_shell_line_twice_and_an_account_called_limithop(self):
        self.shell_setup()
        base.write_json(base.CONFIG, config(accounts={"a": {"tool": "claude"}, "limithop": {"tool": "claude"}}, contexts={}))
        for shell in self.SHELLS:
            with self.subTest(shell=shell[0]):
                r = self.run_([*shell, "%s; %s; limithop --version; a x; echo rc=$?" % (self.LINE, self.LINE)])
                self.assertEqual(r.stdout.splitlines(), [cli.__version__, "<>", "<x>", "rc=7"], r.stderr)
                self.assertIn("limithop run limithop", r.stderr)

    def test_the_shell_line_of_a_package_works_without_path_and_doctor_agrees(self):
        self.VENV = TMP / "shellvenv"  # A path a shebang line can hold.
        self.addCleanup(shutil.rmtree, self.VENV, True)
        python, script, _ = self.install()
        fresh_executable(Path(script), "#!%s\nimport sys\nfrom limithop.cli import main\nsys.exit(main())\n" % python)
        fresh_executable(TMP / "installed bin/claude", '#!/bin/sh\necho "claude $*"\n')
        shell, name = shutil.which("zsh"), ".zshrc"
        if not shell:  # init leaves a shell file alone that it cannot check.
            shell, name = shutil.which("bash"), ".bash_profile" if sys.platform == "darwin" else ".bashrc"
        r = self.run_([script, "init", "--yes", "--shell"], env=self.env(SHELL=shell))
        self.assertEqual(r.returncode, 0, r.stderr)
        rc = self.HOME / name
        self.assertEqual(rc.read_text(), Setup.guarded(shlex.quote(script)) + "\n")
        r = self.run_(["sh", "-c", ". %s; claude x; limithop --version" % shlex.quote(str(rc))])
        self.assertEqual(r.stdout.splitlines(), ["claude x", cli.__version__], r.stderr)
        for argv in ([script], [*self.start(python), "-m", "limithop"]):  # The second is what the menu bar runs.
            out = self.run_([*argv, "doctor"], env=self.env(SHELL=shell, LIMITHOP_SHELL=str(os.getpid()))).stdout
            self.assertTrue(next(l for l in out.splitlines() if "shell line" in l).startswith("ok"), out)

    def test_shell_commands_of_a_checkout_are_unchanged(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), mock.patch.dict(os.environ, PATH="%s:/usr/bin:/bin" % (ROOT / "bin")):
            cli.main(["shell-init"])
        old = "unalias %s 2>/dev/null; eval '%s() { command limithop run %s -- \"$@\"; }'"
        self.assertEqual(buf.getvalue().splitlines(), ["export LIMITHOP_SHELL=$$", *(old % (n, n, n) for n in self.cfg["accounts"])])

    def test_a_checkout_keeps_its_command(self):
        self.assertEqual(install.command("claude"), '"%s" hook claude' % install.executable())


class Security(Base):
    # Fake values only. Provider prefixes are joined at run time so secret scanners do not flag this file.
    FAKE_KEY = "F4ke" * 10
    LEAKS = [("Authorization: Bearer abcdef123456", "abcdef123456"), ("authorization=Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
             ('-H "Authorization: token abcdef123456"', "abcdef123456"), ("send Bearer abcdef123456 along", "abcdef123456"),
             ("password is hunter22", "hunter22"), ("the secret password is hunter22", "hunter22"), ("token: Bearer abc123xyz", "abc123xyz"),
             ("postgres://u:hunter22@db/x", "hunter22"), ("redis://:hunter22@cache:6379", "hunter22"),
             ("AWS_SECRET_ACCESS_KEY=wJalrFAKE/K7MD+bPx", "wJalrFAKE"), ('SecretAccessKey: "wJalrFAKE/K7MD"', "wJalrFAKE"),
             ("aws secret access key = wJalrFAKE/K7MD", "wJalrFAKE"), ("DB_PASSWORD_PROD := hunter22", "hunter22"),
             ("비밀번호는 hunter22", "hunter22"), ("비밀번호가 hunter22 입니다", "hunter22"), ("비번: hunter22", "hunter22"), ("패스워드: hunter22", "hunter22"),
             ('"password": "hunter22"', "hunter22"), ('{\\"password\\": \\"hunter22\\"}', "hunter22"), ('password = "correct horse hunter22"', "hunter22"),
             ("secret: 'correct horse hunter22'", "hunter22"), ("passphrase=hunter22", "hunter22"), ("DB_PASS=hunter22", "hunter22"),
             ("pwd: hunter22", "hunter22"), ("AccountKey=F4keF4keF4ke==;", "F4keF4ke"), ('"client_secret":"abc def hunter22"', "hunter22")]

    def test_mask_hides_common_secret_forms(self):
        for text, secret in self.LEAKS:
            self.assertNotIn(secret, core.mask(text), text)

    def test_mask_hides_provider_tokens_and_keys(self):
        k = self.FAKE_KEY
        for prefix in ("github" + "_pat_", "AI" + "za", "gl" + "pat-", "np" + "m_", "py" + "pi-", "h" + "f_", "sk" + "_live_",
                       "rk" + "_live_", "S" + "G.", "gh" + "p_", "s" + "k-", "AS" + "IA" + "FAKEFAKEFAKEFAKE"):
            self.assertNotIn(k[:16], core.mask("key %s%s end" % (prefix, k)), prefix)
        head, tail = "-----BEGIN RSA " + "PRIVATE KEY-----", "-----END RSA " + "PRIVATE KEY-----"
        body = "MIIFAKE0000\nabcFAKE1111\n"
        for text in (head + "\n" + body + tail + "\nafter", "secret: " + head + "\n" + body + tail + "\nafter", head + "\n" + body):
            out = core.mask(text)
            self.assertNotIn("FAKE", out, text)
            self.assertEqual("after" in out, "after" in text)

    # One row per step of core.MASKS: (text, what must be gone). Every value is made up.
    EXAMPLES = {
        "private_key": [("-----BEGIN " + "OPENSSH PRIVATE KEY-----\nFAKEBODY", "FAKEBODY")],
        "token": [("key %s%s end" % (p, "F4ke" * 10), "F4keF4ke") for p in (
            "ya2" + "9.", "GOC" + "SPX-", "1/" + "/0", "xa" + "pp-", "wh" + "sec_", "hv" + "s.", "dck" + "r_pat_", "ATA" + "TT3", "dop" + "_v1_",
            "shp" + "at_", "gl" + "sa_")] + [  # coloured terminal output
            ("\x1b[32ms" + "k-" + "F4ke" * 10 + "\x1b[0m", "F4keF4ke"), ("\x1b]0;title\x07s" + "k-" + "F4ke" * 10, "F4keF4ke"),
            ("\x1b(B\x1b[1;31ms" + "k-" + "F4ke" * 10, "F4keF4ke")],
        "webhook": [("https://hooks.slack.com/services/T000/B000/hunter22", "hunter22")],
        "url_password": [("postgres://u:hunter22@db/x", "hunter22")],
        "url_token": [("git clone https://F4keF4keF4ke@host/r.git", "F4keF4ke"), ("http://F4keF4keF4ke@host", "F4keF4ke")],
        "signed_query": [("GET /f?a=1&sig=hunter22&b=2", "hunter22"), ("?X-Amz-Signature=hunter22", "hunter22")],
        "curl_user": [("curl -u admin:hunter22 https://h/x", "hunter22"), ("curl --user=admin:hunter22 h", "hunter22"),
                      ("curl -U 'admin:hunter22' h", "hunter22")],
        "cookie": [("Cookie: session=hunter22; a=b", "hunter22"), ("Set-Cookie: sid=hunter22; Path=/", "hunter22")],
        "authorization": [("Authorization: Bearer abcdef123456", "abcdef123456")],
        "bearer": [("send Bearer abcdef123456 along", "abcdef123456")],
        "name_value": [('{"name":"DB_PASSWORD","value":"hunter22"}', "hunter22"), ('- name: DB_PASSWORD\n  value: "hunter22"', "hunter22"),
                       ("- name: API_TOKEN\n  value: hunter22", "hunter22"), ("name: DB_PASS\nvalue: hunter22", "hunter22")],
        "assigned": [(t, "hunter22") for t in (
            "**Password:** hunter22", "`password`: `hunter22`", "`DB_PASSWORD` = `hunter22`", "Password (prod): hunter22",
            "비밀번호(운영): hunter22", "password -> hunter22", "password is now hunter22", "password:\n  hunter22", "password: |\n  hunter22",
            "passwords:\n  - hunter22", '["password"]: ["hunter22"]', 'passwords = ["hunter22"]', 'password = """hunter22"""',
            "- **Token**: hunter22", "password%3Dhunter22")],
        "table_row": [("| password | hunter22 |", "hunter22"), ("| DB_PASSWORD | `hunter22` |", "hunter22")],
        "worded": [("set the password to hunter22", "hunter22"), ("changed the password from hunter22 to Y9zz", "hunter22"),
                   ("changed the password from hunter22 to Y9zz", "Y9zz"), ("use this token as hunter22", "hunter22")],
        "short_name": [(t, "hunter22") for t in (
            "PASS=hunter22", "DB_PW=hunter22", "pw: hunter22", "ENCRYPTION_KEY=hunter22", "JWT_SIGNING_KEY: hunter22", "APP_KEY=hunter22",
            "CREDENTIALS=hunter22", "client-key-data: hunter22", "master key = hunter22")],
        "xml": [("<password>hunter22</password>", "hunter22"), ("<db.password>hunter22</db.password>", "hunter22")],
        "ko_label": [(t, "hunter22") for t in ("토큰: hunter22", "API 키 = hunter22", "인증키(운영): hunter22", "시크릿 키: **hunter22**")],
        "for_whom": [("Password for admin: hunter22", "hunter22"), ("token for the CI user = hunter22", "hunter22")],
        "ko_bracket": [("비밀번호(hunter22)로 로그인", "hunter22"), ("암호(hunter22) 입력", "hunter22")],
        "next_line": [("Password\nhunter22", "hunter22"), ("**Token**\n  hunter22", "hunter22"), ("비밀번호\nhunter22\n", "hunter22")],
        "spaced": [("password hunter22", "hunter22"), ("the token `abc` here", "abc"), ('secret "abc def"', "abc def"),
                   ("password              hunter22", "hunter22"), ("password password123hunter", "123hunter"), ("token token_hunter22", "hunter22")],
    }

    def test_a_start_does_not_prepare_what_only_memos_and_lookups_need(self):
        """Every hook call pays for what is loaded at the start."""
        code = ("import re, sys; sys.path.insert(0, sys.argv[1]); seen = []; real = re.compile\n"
                "re.compile = lambda p, f=0: (seen.append(str(p)), real(p, f))[1]\n"
                "import limithop.cli, limithop.hook\n"
                "print([p for p in seen if 'passphrase' in p or 'PRIVATE KEY' in p], 'concurrent.futures' in sys.modules)")
        r = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, str(ROOT / "src")], capture_output=True, text=True)
        self.assertEqual((r.stdout.strip(), r.stderr), ("[] False", ""))

    def test_each_mask_step_has_examples_that_it_hides(self):
        self.assertEqual([name for name, _ in core.MASKS], list(self.EXAMPLES))
        for name, rows in self.EXAMPLES.items():
            for text, secret in rows:
                out = core.mask(text)
                self.assertNotIn(secret, out, (name, text, out))
                self.assertEqual(core.mask(out), out, (name, text))  # a second pass finds nothing new

    def test_mask_keeps_the_label(self):
        h = "[hidden]"
        for text, want in (("password: hunter22", "password: %s" % h), ("set the password to hunter22", "set the password to %s" % h),
                           ("curl -u admin:hunter22 h", "curl -u %s h" % h), ("비밀번호(운영): hunter22", "비밀번호(운영): %s" % h),
                           ("the secret password is hunter22", "the secret password is %s" % h)):
            self.assertEqual(core.mask(text), want)

    def test_mask_keeps_work_text(self):
        # Invented sentences: they only have to contain the words.
        for text in ("sample sentence with token refresh and password reset in it", "docker run -u 1000:1000 img", "git push -u origin main",
                     "cookie = parse(request)", "the token count is 5000", "reset the password form", "rotate the secret when it expires",
                     "the authorization flow and the bearer certificate", "see https://example.com:8080/@me and git@github.com:o/r.git",
                     "run pwd first, then bypass the check", "--- PASS: TestLogin (0.00s)", "risk-management and task-scheduling work",
                     "비밀번호 예시 문장입니다", "비밀번호 낱말이 든 예시", "암호 낱말이 든 예시", "패스워드 낱말이 든 예시",
                     "비번 낱말이 든 예시", "secret 낱말이 든 예시", "api key 낱말이 든 예시", "token 낱말이 든 30분 예시",
                     "password hunter", "def get_token(self) -> str:", "토큰 낱말이 든 예시", "토큰은 30개라는 예시",
                     "비밀번호(8자 이상)를 입력", "Password\nreset instructions follow", "fn read_secret(id: u32) -> Result<String>"):
            self.assertEqual(core.mask(text), text)

    def test_mask_is_fast_on_hostile_input(self):
        for unit in ("a", " ", "password ", "password", 'password "', "secret_a", "a://a:", "-----BEGIN PRIVATE KEY-----", "eyJ", "authorization ", "bearer ", "password |", "| password ", "password (", "name: password\n", "name: ", " -u a", " -u a:",
                     "cookie: a", "https://", "http://a", "?sig=", "pass=", "password to ", 'password """', "password -", "password **"):
            for text in ((unit * (1_000_000 // len(unit))), "password" + unit * (1_000_000 // len(unit))):
                begun = time.process_time()
                core.mask(text)
                # Normally under a second. Room for slow machines: a pattern that backtracks would take minutes.
                self.assertLess(time.process_time() - begun, 4, repr(text[:30]))

    def test_mask_is_fast_on_a_whole_transcript(self):
        line = "set the password to hunter22; token: abc, docker run -u 1000:1000 https://h/x?sig=1 cookie: a=b name: TOKEN 비밀번호 화면\n"
        for text in (line * (4_000_000 // len(line)), ("plain words of an ordinary answer " * 4 + "\n") * 29_000):
            begun = time.process_time()
            core.mask(text)
            self.assertLess(time.process_time() - begun, 20)

    def test_memo_masks_only_the_head_of_a_huge_text(self):
        seen, real = [], core.mask
        self.patch(core, "mask", lambda s: seen.append(len(s)) or real(s))
        huge = "plain words " * 100_000
        text = self.memo(asks=[huge], says=[huge]).read_text()
        self.assertLessEqual(max(seen), 200_000)
        self.assertIn("plain words", text)

    def test_token_across_the_masking_limit_does_not_move_into_the_memo(self):
        # A long key block shrinks to one word, which would pull the half token at the limit up into what is kept.
        head, tail = "-----BEGIN " + "PRIVATE KEY-----\n", "\n-----END " + "PRIVATE KEY-----\n"
        token = "gh" + "p_" + self.FAKE_KEY
        ask = head + "A" * (199_990 - len(head) - len(tail)) + tail + token
        for text in (self.memo(asks=[ask]).read_text(), self.memo(says=[ask]).read_text()):
            self.assertNotIn("gh" + "p_", text)

    def test_control_characters_are_dropped(self):
        out = core.mask("a\x1b]0;title\x07b\r\x9bc\td\ne\x1b[31mf\x1b[0m\x08")
        self.assertEqual(out, "abc\td\nef")
        text = self.memo(asks=["x\x1b[2Jy"], cwd=WORK / "a\x1bb").read_text()
        self.assertNotIn("\x1b", text)

    def memo(self, asks=(), says=(), cwd=None, reason="t"):
        t = mock.Mock()
        t.name, t.read.return_value = "claude", {"asks": list(asks), "says": list(says)}
        return core.write_handoff(self.cfg, t, str(cwd or WORK), "s1", "tr", reason)

    def fake_git(self, body):
        d = TMP / "gitbin"
        d.mkdir(exist_ok=True)
        (d / "git").write_text('#!/bin/sh\n[ "$1" = warm ] && exit 0\n' + body)
        (d / "git").chmod(0o755)
        subprocess.run([str(d / "git"), "warm"])  # macOS can take seconds to start a new script the first time.
        self.patch_env("PATH", "%s:%s" % (d, os.environ["PATH"]))

    def patch_env(self, k, v):
        p = mock.patch.dict(os.environ, {k: v})
        p.start()
        self.addCleanup(p.stop)

    def test_memo_masks_before_cutting(self):
        token = "gh" + "p_" + self.FAKE_KEY  # Cut in the middle it no longer matches its pattern.
        text = self.memo(asks=["x" * 690 + " " + token], says=["y" * 2490 + " " + token], reason="password=hunter22").read_text()
        self.assertNotIn("F4ke", text)
        self.assertNotIn("hunter22", text)

    def test_memo_masks_git_output(self):
        token = "gh" + "p_" + self.FAKE_KEY  # Starts 20 characters before the cut: cut first, it would no longer be recognised.
        self.fake_git('case "$*" in *get-regexp*) exit 1;; *status*) printf "x%%2979s%%s\\n" "" %s;; *--show-current*) echo "token=hunter22";;'
                      ' *) echo "password is hunter22";; esac\n' % token)
        self.patch(core, "GIT_SECONDS", 30)
        text = self.memo().read_text()
        self.assertIn("Branch: ", text)  # the git output did reach the memo
        self.assertNotIn("hunter", text)
        self.assertNotIn("F4ke", text)

    def test_memo_leaves_the_users_folder_mode_alone(self):
        mine = TMP / "Documents"
        shutil.rmtree(mine, ignore_errors=True)
        mine.mkdir()
        mine.chmod(0o755)
        self.cfg["handoff_dir"] = str(mine)
        self.assertEqual(self.memo().stat().st_mode & 0o777, 0o600)
        self.assertEqual(mine.stat().st_mode & 0o777, 0o755)
        self.cfg["handoff_dir"] = str(mine / "made/here")
        self.memo()
        self.assertEqual([(mine / p).stat().st_mode & 0o777 for p in (".", "made", "made/here")], [0o755, 0o700, 0o700])

    def test_memo_keeps_its_own_folders_private(self):
        own = base.STATE_DIR / "handoff/w"
        own.mkdir(parents=True)
        own.chmod(0o755)
        own.parent.chmod(0o755)
        self.cfg["handoff_dir"] = str(base.STATE_DIR / "handoff/{context}")
        self.memo()
        self.assertEqual([p.stat().st_mode & 0o777 for p in (own, own.parent)], [0o700, 0o700])

    def test_memo_and_session_list_survive_lone_surrogates(self):
        text = self.memo(asks=["cut \udc80 off"], says=["\ud83d"]).read_text(encoding="utf-8")
        self.assertIn("cut ? off", text)
        core.mask("\ud83d").encode("utf-8")

    def test_git_takes_no_locks_and_runs_no_repository_programs(self):
        log = TMP / "gitlog"
        self.patch(core, "GIT_SECONDS", 30)
        self.fake_git('echo "$*" >> %s\ncase "$*" in *get-regexp*) exit 1;; esac\nprintf "\\377name\\n"\n' % shlex.quote(str(log)))
        self.assertIn("name", self.memo().read_text(encoding="utf-8"))
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 5)
        for line in lines:
            self.assertTrue(line.startswith("--no-optional-locks -c core.fsmonitor=false "), line)
        self.assertIn("--no-show-signature", lines[-1])

    def test_git_calls_share_one_time_budget(self):
        log = TMP / "gitlog2"
        self.fake_git('echo . >> %s\nexec sleep 5\n' % shlex.quote(str(log)))
        self.patch(core, "GIT_SECONDS", 2)
        begun = time.monotonic()
        self.memo()
        self.assertLess(time.monotonic() - begun, 4.5)
        self.assertEqual(log.read_text().count("."), 1)

    def repository(self):
        repo = TMP / "repo"
        shutil.rmtree(repo, ignore_errors=True)
        repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True)
        (repo / ".gitattributes").write_text("*.txt filter=x\n")
        (repo / "f.txt").write_text("one\n")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "first commit"], check=True)
        return repo

    def test_repository_filters_are_not_run(self):
        self.patch(core, "GIT_SECONDS", 30)
        repo, ran = self.repository(), TMP / "filter-ran"
        ran.unlink(missing_ok=True)
        self.assertIn("first commit", self.memo(cwd=repo).read_text())
        subprocess.run(["git", "-C", str(repo), "config", "filter.x.clean", "touch %s; cat" % shlex.quote(str(ran))], check=True)
        (repo / "f.txt").write_text("two\n")  # same size, so status has to look at the content
        os.utime(repo / "f.txt", (1, 1))
        text = self.memo(cwd=repo).read_text()
        self.assertFalse(ran.exists())
        self.assertIn("first commit", text)
        self.assertIn("filters of its own", text)

    def filtered(self, repo, ran, name="f.txt"):
        subprocess.run(["git", "-C", str(repo), "config", "filter.x.clean", "touch %s; cat" % shlex.quote(str(ran))], check=True)
        (repo / name).write_text("two\n")
        os.utime(repo / name, (1, 1))

    def git(self, repo, *args):
        return core._git(str(repo), time.monotonic() + 30, *args)

    def test_filters_of_a_submodule_are_not_run(self):
        self.patch(core, "GIT_SECONDS", 30)
        repo, ran = self.repository(), TMP / "sub-ran"
        ran.unlink(missing_ok=True)
        inner = TMP / "inner"
        shutil.rmtree(inner, ignore_errors=True)
        shutil.copytree(repo, inner)
        subprocess.run(["git", "-C", str(repo), "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sub"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "add sub"], check=True)
        self.filtered(repo / "sub", ran)
        ran.unlink(missing_ok=True)
        self.memo(cwd=repo)
        self.assertFalse(ran.exists())

    def test_filters_of_a_worktree_config_are_not_run(self):
        self.patch(core, "GIT_SECONDS", 30)
        repo, ran = self.repository(), TMP / "wt-ran"
        ran.unlink(missing_ok=True)
        subprocess.run(["git", "-C", str(repo), "config", "extensions.worktreeConfig", "true"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "--worktree", "filter.x.clean", "touch %s; cat" % shlex.quote(str(ran))], check=True)
        (repo / "f.txt").write_text("two\n")
        os.utime(repo / "f.txt", (1, 1))
        self.assertIn("filters of its own", self.memo(cwd=repo).read_text())
        self.assertFalse(ran.exists())

    def test_lfs_extension_of_the_repository_stops_the_status(self):
        self.patch(core, "GIT_SECONDS", 30)
        repo = self.repository()
        subprocess.run(["git", "-C", str(repo), "config", "lfs.extension.x.clean", "evil"], check=True)
        self.assertIn("filters of its own", self.memo(cwd=repo).read_text())

    def test_repository_hooks_are_off(self):
        repo = self.repository()
        subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", str(repo / "hooks")], check=True)
        self.assertEqual(self.git(repo, "config", "core.hooksPath"), (0, os.devnull))

    def test_git_cannot_fetch(self):
        repo, ran = self.repository(), TMP / "fetch-ran"
        ran.unlink(missing_ok=True)
        for k, v in (("protocol.ext.allow", "always"), ("remote.origin.url", "ext::sh -c touch%% %s" % ran)):
            subprocess.run(["git", "-C", str(repo), "config", k, v], check=True)
        subprocess.run(["git", "-C", str(repo), "fetch", "-q", "origin"], capture_output=True)
        self.assertTrue(ran.exists())  # the set-up does start a program when git may fetch
        ran.unlink()
        self.assertNotEqual(self.git(repo, "fetch", "origin")[0], 0)
        self.assertFalse(ran.exists())
        self.assertEqual(self.git(repo, "-c", "alias.e=!printenv GIT_NO_LAZY_FETCH", "e"), (0, "1"))

    def test_memo_says_when_the_repository_cannot_be_checked(self):
        self.patch(core, "GIT_SECONDS", 30)
        self.fake_git('case "$*" in *get-regexp*) exit 129;; *) echo ok;; esac\n')
        text = self.memo().read_text()
        self.assertIn("could not be checked safely", text)
        self.assertNotIn("filters of its own", text)

    def test_memo_leaves_no_temporary_file(self):
        with mock.patch.object(core.os, "replace", side_effect=OSError("no")):
            self.assertRaises(OSError, self.memo)
        self.assertEqual([p.name for p in (base.STATE_DIR / "handoff/w").iterdir()], [])

    def test_memo_does_not_write_through_a_planted_link(self):
        folder, victim = base.STATE_DIR / "handoff/w", TMP / "victim"
        folder.mkdir(parents=True)
        victim.write_text("keep")
        (folder / ("work-s1.%d.tmp" % os.getpid())).symlink_to(victim)
        self.assertEqual(self.memo().stat().st_mode & 0o777, 0o600)
        self.assertEqual(victim.read_text(), "keep")

    def test_folder_names_with_joined_emoji_work_and_direction_overrides_do_not(self):
        fine = [WORK / "a \U0001F469\u200d\U0001F4BB", WORK / "می\u200cخواهم"]
        bad = [WORK / "x\u202ey", WORK / "x\u2067y"]
        for f in fine + bad:
            f.mkdir(exist_ok=True)
        self.patch(launch, "THROWAWAY", ())
        self.patch(REGISTRY["claude"], "folders", lambda acc: iter([(1, str(f)) for f in fine + bad]))
        self.assertEqual(sorted(launch.recent(self.cfg)["a"]), sorted(map(str, fine)))

    def test_hop_instruction_from_the_chat_is_masked(self):
        self.patch(core, "refresh", lambda *a: {})
        d = self.supervise()
        self.patch(mcp, "_run", lambda: (d, {"launch": 1}, {}))
        self.patch(mcp, "_stops", lambda cfg, found: ("", [{"kind": "tool", "account": "codex", "label": "codex", "used": 0}]))
        mcp.hop(self.cfg, {"next": "use password=hunter22"})
        self.assertNotIn("hunter22", (d / "asked.json").read_text())

    def test_menu_bar_usage_rows_cannot_gain_parameters(self):
        base.write_json(base.CACHE, {"_at": time.time(), "a": {"at": time.time(), "failed": False, "rows": [
            {"name": "x\ny | bash=z", "used": 1, "resets": "r | bash=z\n--q", "kind": "main"}]}})
        self.patch(core, "refresh", lambda *a: base.read_json(base.CACHE))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.main(["menubar"])
        line = next(x for x in out.getvalue().splitlines() if x.startswith("x y"))
        self.assertEqual(line.count("|"), 1, line)
        self.assertNotIn("\n--q", out.getvalue())

    def test_menu_bar_lines_cannot_gain_parameters(self):
        bad = [str(WORK / n) for n in ('q"x', "n\nx", "r\rx", "u\u2028x", "p|bash=x", "c\x03x")]
        good = str(WORK / "fine 한글")
        for f in [*bad, good]:
            os.makedirs(f, exist_ok=True)
        self.patch(launch, "THROWAWAY", ())
        self.patch(REGISTRY["claude"], "folders", lambda acc: iter([(1, f) for f in [*bad, good]]))
        self.assertEqual(launch.recent(self.cfg)["a"], [good])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli._item("/x", 1, "a\rb\n--c | bash=y", "open", "a")
            cli._item("/x", 1, "t", "open", 'x" bash="y')
            cli._item("/x", 1, "t", "open", "x\ny")
        self.assertEqual(buf.getvalue().splitlines(), ['--a b --c / bash=y | bash="/x" param1="open" param2="a" terminal=false refresh=true'])

    def test_open_refuses_control_characters_in_the_folder(self):
        folder = WORK / "c\x15x"
        folder.mkdir()
        self.patch(launch, "available", lambda cfg: ["terminal"])
        with mock.patch.object(launch.subprocess, "run") as run:
            self.assertRaises(base.ConfigError, launch.open_session, self.cfg, "a", str(folder))
        run.assert_not_called()


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
