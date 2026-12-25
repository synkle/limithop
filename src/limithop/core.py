"""Usage cache, choice of the next stop, handoff memo."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from .i18n import L
from .base import CACHE, SESSIONS, STATE_DIR, context_of, read_json, real, write_json
from .settings import COMPANY
from .boot import CODE
from .tools import REGISTRY, tool_of

try:
    import fcntl
except ImportError:  # Windows only shows usage and settings. Overlapping lookups just leave the last value.
    fcntl = None

STALE = 3600        # Older values never trigger a warning or a switch.
BLOCK_FOR = 3600    # An account or model that really hit its limit is skipped for this long.
GIT_SECONDS = 6     # For all git calls of one memo together: the hook is stopped after 20 seconds.

# What a memo and a session list must not carry to another company. Small steps, run one after another. Each hides
# only the secret (group v, and w) and leaves the label, so that no step takes away what a later one looks for.
# Every repetition is bounded or cannot be split in two ways, to stay fast on long input. Best effort, not a promise.
_WORD = r"(?:password|passwd|secret|token|passphrase|api[ _-]?key|access[ _-]?key|private[ _-]?key|비밀번호|비번|암호|패스워드)"
# The word and the rest of the name it is part of (DB_PASSWORD_PROD). Taken once and never given back, or long runs are slow.
_LABEL = _WORD + r"(?=(?P<name>(?:[A-Za-z0-9_]|-(?!>)){0,40}))(?P=name)"
# A value: """TOML""", \"escaped\", "double", 'single', `backtick` or one word.
_VALUE = (r"(?P<v>\"\"\"[\s\S]{0,400}?\"\"\"|\\{1,8}[\"'][^\"'\n]*(?:\\{1,8}[\"'])?"
          r"|\"(?:[^\"\\\n]|\\.)*\"?|'[^'\n]*'?|`[^`\n]*`?|\S+)")
_DECORATION = r"[ \t*`\"'\\\]]{0,8}"  # Between a label and what follows it: Markdown, the closing quote of a JSON key.
_ASSIGNS = r"(?::=|=>|(?<!\))(?<!\) )->|→|==|%3[Dd]|[:=：])"  # ") ->" is a return type
_PARTICLE = r"(?:(?:는|은|가|이|를|을)(?=\s{0,8}[!-~])|[ \t]{1,8}(?:is|was)(?:[ \t]{1,8}now)?(?![A-Za-z]))"
_USERPASS = r"(?!\d{1,6}:\d)(?P<v>[^\s:\"'/]{1,128}:[^\s\"'/][^\s\"']*)"  # not uid:gid
# Kept as text: re compiles a step when the first memo needs it and remembers it. Every hook call would pay for it here.
MASKS = [
    # A PEM private key, also one that was cut off before its END line.
    ("private_key", r"(?P<v>-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY[A-Z ]{0,10}-----[\s\S]*?(?:-----END [A-Z0-9 ]{0,60}-----|\Z))"),
    # Tokens that are recognisable by how they start.
    ("token", r"(?P<v>(?:(?:(?<![A-Za-z0-9])|(?<=\\[nrt]))sk-[A-Za-z0-9_-]{8}|[sr]k_(?:live|test)_[A-Za-z0-9]{8}|xox[a-z]-|gh[pousr]_[A-Za-z0-9]{20}"
              r"|github_pat_\w{20}|(?:AKIA|ASIA)[0-9A-Z]{16}|AIza[A-Za-z0-9_-]{20}|glpat-[A-Za-z0-9_-]{10}|npm_[A-Za-z0-9]{20}|pypi-[A-Za-z0-9_-]{20}"
              r"|SG\.[A-Za-z0-9_-]{16}|hf_[A-Za-z0-9]{20}|eyJ[A-Za-z0-9_-]{20}"
              r"|(?:ya29\.|GOCSPX-|1//0|xapp-|whsec_|hvs\.|dckr_pat_|ATATT3|dop_v1_|shpat_|glsa_)[A-Za-z0-9_=-]{16})[A-Za-z0-9_.=-]*)"),
    # A Slack webhook address is itself the credential.
    ("webhook", r"(?<=hooks\.slack\.com/services/)(?P<v>[A-Za-z0-9/]{8,})"),
    # user:password@ in an address.
    ("url_password", r"(?<=://)(?P<v>[^\s/:@]{0,256}:[^\s/]{1,512})(?=@)"),
    # https://token@host
    ("url_token", r"(?:(?<=https://)|(?<=http://))(?P<v>[^\s/:@\"'<>]{8,512})(?=@)"),
    # The signature of a signed address.
    ("signed_query", r"(?i:(?<=[?&])(?:sig|signature|x-(?:amz|goog)-signature)=(?P<v>[^\s&\"'<>]+))"),
    # curl -u user:password
    ("curl_user", r"(?:(?<=[\s\"'](?:-u|-U))[ =]?|(?<=--user)[ =])[\"']?" + _USERPASS),
    # Cookie and Set-Cookie headers.
    ("cookie", r"(?i:cookie[\"']?[ \t]{0,40}[:=][ \t]{0,40}[\"']?(?=[^\s=;\"']{1,128}=)(?P<v>[^\n\"']+))"),
    ("authorization", r"(?i:authorization[\\\"']{0,9}\s{0,40}[:=]\s{0,40}[\\\"']{0,9}(?:(?:bearer|basic|token|apikey|digest)\s{1,40})?(?P<v>[^\s\"']+))"),
    # A bearer token on its own. It needs a digit, so that "bearer certificate" stays.
    ("bearer", r"(?i:bearer\s{1,40}(?=[A-Za-z._~+/=-]{0,200}[0-9])(?P<v>[A-Za-z0-9._~+/=-]{8,}))"),
    # "name": "DB_PASSWORD", "value": … as in Kubernetes files and JSON.
    ("name_value", r"(?i:(?<![A-Za-z])(?:name|key)[\"']?[ \t]{0,8}[:=][ \t]{0,8}[\"']?[\w.-]{0,60}?(?:" + _WORD
                   + r"|(?<![A-Za-z])(?:pass|pw)|(?:encryption|signing|master|app)[_-]?key)[\w.-]{0,40}[\"']?\s{0,8},?\s{0,40}"
                   r"[\"']?value[\"']?[ \t]{0,8}[:=][ \t]{0,8}" + _VALUE + r")"),
    # password: …, password is …, 비밀번호는 …, also over a line break, a YAML block or list, or in brackets.
    ("assigned", r"(?i:" + _LABEL + r"(?:[ \t*`\"'\\]{0,8}\([^()\n]{0,40}\))?" + _DECORATION
                 + r"(?:" + _PARTICLE + r"\s{0,200}(?:" + _ASSIGNS + r"\s{0,200})?|\s{0,200}" + _ASSIGNS + r"\s{0,200})"
                 r"(?:[|>][+-]?[ \t]{0,40}\n\s{0,200})?(?:-[ \t]{1,40})?(?:[\[{(]\s{0,40})?(?:\*{1,3}[ \t]{0,4})?"
                 r"(?:(?:bearer|basic|token)[ \t]{1,40})?" + _VALUE + r")"),
    # A Markdown table row: | password | … |
    ("table_row", r"(?im)^[ \t]{0,40}\|[^|\n]{0,40}?" + _WORD + r"[^|\n]{0,40}\|[ \t]{0,40}(?P<v>[^|\s](?:[^|\n]{0,200}[^|\s])?)"),
    # set the password to …, changed it from … to …
    ("worded", r"(?i:" + _LABEL + r"[\"'`]?[ \t]{1,8}(?:to|from|as)(?![A-Za-z])[ \t]{0,8}(?=\S{0,128}[0-9])" + _VALUE
               + r"(?:[ \t]{1,8}to[ \t]{1,8}(?=\S{0,128}[0-9])(?P<w>\S+))?)"),
    # Short names, only when a value is assigned: they are ordinary words otherwise. "--- PASS:" is a test result.
    ("short_name", r"(?<!--- )(?i:(?:(?<![A-Za-z0-9])(?:pass|pw)|pwd|(?:encryption|signing|master|app|account)[ _-]?key|credentials?|key-data)"
                   r"[\"'`]?[ \t]{0,40}[:=：][ \t]{0,40}(?:\*{1,3}[ \t]{0,4})?" + _VALUE + r")"),
    # <password>…</password>
    ("xml", r"(?i:<[\w.:-]{0,40}?" + _WORD + r"[\w.:-]{0,40}>(?P<v>[^<\n]{1,400})(?=</))"),
    # 토큰: …, API 키 = … Only with a colon or equals sign: "토큰은 30개라는 예시" is ordinary text.
    ("ko_label", r"(?i:(?:토큰|시크릿|(?:api|인증|비밀|개인|액세스|시크릿)[ _-]?키)(?:\([^()\n]{0,40}\))?[ \t*`\"']{0,8}[:=：][ \t]{0,40}"
                 r"(?:\*{1,3}[ \t]{0,4})?" + _VALUE + r")"),
    # Password for admin: …
    ("for_whom", r"(?i:" + _WORD + r"[ \t]for[ \t][^\s:=][^\n:=]{0,60}[:=][ \t]{1,8}" + _VALUE + r")"),
    # 비밀번호(…)로: plain letters and signs with a digit in them, not a note such as "(8자 이상)".
    ("ko_bracket", r"(?:비밀번호|비번|암호|패스워드|토큰|시크릿)\((?P<v>[!-'*-~]{0,60}?[0-9][!-'*-~]{0,60})\)"),
    # A label alone on its line, then one word with a digit alone on the next.
    ("next_line", r"(?im)^[ \t]{0,8}[*#>`]{0,4}[ \t]{0,4}" + _WORD + r"[*`:]{0,3}[ \t]{0,8}\n[ \t]{0,40}(?P<v>(?=\S{0,128}[0-9])\S+)(?=[ \t]*$)"),
    # Only a space between them. Hidden when the word looks like a secret, see _hide_if_secretive.
    ("spaced", r"(?i:" + _LABEL + r"[ \t]{1,200}(?!" + _WORD + r"(?![A-Za-z0-9_-]))" + _VALUE + r")"),  # not "secret access_key …"
]
_MARK = "\0"  # Stands for hidden text while the steps run.
_HIDDEN = re.compile("\0[]})\"'`,;.|>*]*")
# Colour, title and other terminal sequences go as a whole: "[32m" left behind would be glued to what follows.
_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]{0,2000}(?:\x07|\x1b\\)|[()][0-~])")
MASK_LIMIT = 200_000  # Characters of one text that are looked at, to keep the time bounded.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # Terminal control characters.


def _hide(m) -> str:
    out, at = m.group(), m.start()
    for group in ("w", "v"):  # The later one first, so that the positions of the other stay.
        # Nothing to do where only closing punctuation is left around what an earlier step hid.
        if m.groupdict().get(group) is not None and not _HIDDEN.fullmatch(m.group(group)):
            a, b = m.span(group)
            out = out[:a - at] + _MARK + out[b - at:]
    return out


def _hide_if_secretive(m) -> str:
    """"password hunter22", but not "password reset": a digit or a quote. A function, a lookahead would be very slow."""
    return _hide(m) if re.search(r"[0-9\"'`]", m.group("v")[:200]) else m.group()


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
        from concurrent.futures import ThreadPoolExecutor  # Not at the top: every hook call would load it.
        names = list(cfg["accounts"])
        with ThreadPoolExecutor(max(1, len(names))) as ex:
            for name, rows in zip(names, ex.map(one, names)):
                old = cache.get(name) or {}
                if rows and old.get("rows"):
                    _unblock(cfg, name, old["rows"], rows)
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
    subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", "-c", CODE, str(Path(__file__).absolute().parents[1]),
                      "refresh", "--if-older", str(max_age)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                     env={k: v for k, v in os.environ.items() if k not in ("PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__")})


def _reset_passed(resets: str, at: float) -> bool:
    """True if the window reset between the lookup at `at` and now. resets is "MM/DD HH:MM" local time."""
    try:
        year = time.localtime(at).tm_year
        t = datetime.strptime("%d/%s" % (year, resets), "%Y/%m/%d %H:%M")
        if t.timestamp() < at - 180 * 86400:  # Looked up in December, resets in January.
            t = t.replace(year=year + 1)
        return at < t.timestamp() <= time.time()
    except (ValueError, TypeError, OverflowError):
        return False


def _summary(rows: list) -> dict:
    """main is None when the tool reported no overall limit: unknown, not empty."""
    return {"main": max([r["used"] for r in rows if r["kind"] == "main"], default=None),
            "models": {r["name"]: r["used"] for r in rows if r["kind"] == "model"}}


def usage(name: str, cache: dict | None = None) -> dict | None:
    e = ((read_json(CACHE, {}) if cache is None else cache) or {}).get(name)
    if not e or not e.get("rows"):
        return None
    # A lookup can be up to an hour old. A window that reset since then is empty again.
    rows = [dict(r, used=0) if _reset_passed(r.get("resets"), e["at"]) else r for r in e["rows"]]
    return {**_summary(rows),
            "limits": rows, "age": int(time.time() - e["at"]), "failed": bool(e.get("failed"))}


def level(u: dict, model: str) -> tuple[int, str]:
    """(percent, name) of the limit this model will hit first."""
    best = (u["main"] or 0, L("overall limit"))
    for name, used in u["models"].items():
        if name.lower() in (model or "").lower() and used >= best[0]:
            best = (used, L("%s limit") % name)
    return best


# ---------- blocked accounts ----------

def mark_blocked(account: str, model: str, error: str) -> str:
    """Block only the model the error names, otherwise the whole account. Returns that model, or "*"."""
    m = re.search(r"hit your (\S+)(?: \d[\d.]*)? limit|keep using (\S+)|((?i:fable|opus|sonnet|haiku))(?: \d[\d.]*)? limit reached", error or "")
    word = next((g for g in m.groups() if g), "").lower() if m else ""
    # Other words name a window ("5-hour", "monthly") or the tool itself. A block under such a word would match no model.
    named = word in ("fable", "opus", "sonnet", "haiku") or word in (model or "").lower()
    scope = word if word and named and word not in ("session", "weekly", "usage", "claude") else "*"
    path = STATE_DIR / "blocked.json"
    data = {k: v for k, v in (read_json(path, {}) or {}).items() if v > time.time()}
    data["%s|%s" % (account, scope)] = time.time() + BLOCK_FOR
    write_json(path, data)
    return scope


def _unblock(cfg: dict, account: str, before: list, after: list) -> None:
    """A lookup that shows the level went down to below warn means the limit has reset: drop the block early."""
    path = STATE_DIR / "blocked.json"
    data = read_json(path, {}) or {}
    old, new, done = _summary(before), _summary(after), []
    for key in data:
        a, scope = key.rsplit("|", 1)
        if a != account or new["main"] is None:
            continue
        was, now = [(u["main"] or 0) if scope == "*" else level(u, scope)[0] for u in (old, new)]
        # An account-wide block can also come from credits, billing or a limit not shown in main. Only drop it when main was full.
        if now < was and now < cfg["warn"] and (scope != "*" or was >= cfg["switch"]):
            done.append(key)
    if done:
        try:
            write_json(path, {k: v for k, v in data.items() if k not in done})
        except OSError:
            pass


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
    if fb and u and u["main"] is not None and u["age"] < STALE and fb.lower() not in (model or "").lower() and not is_blocked(account, fb) and level(u, fb)[0] < ceiling:
        return {"kind": "model", "account": account, "model": fb, "used": level(u, fb)[0],
                "label": L("Continue on the same account (%s) with %s") % (account, fb)}


def _account(cfg, name, cache, ceiling, kind, label):
    u = usage(name, cache)
    # Never send work to a logged-out account or one with stale numbers.
    if u and not u["failed"] and u["age"] < STALE and u["main"] is not None and u["main"] < ceiling and not is_blocked(name) \
            and not tool_of(cfg, name).ready(cfg["accounts"][name]):
        return {"kind": kind, "account": name, "model": _model_for(cfg, name, u), "used": u["main"], "label": label}


def _hand_over(cfg: dict, name: str) -> str:
    return L("Hand over to %s (sends your work to %s)") % (name, COMPANY[cfg["accounts"][name]["tool"]])


def ident(cfg: dict, account: str, env: dict | None = None) -> list:
    """What an account name stands for, to notice that the config changed under it. env holds the home variables of the
    supervisor: a hook runs inside the tool, where they can differ, and both have to resolve the same folder."""
    a = cfg["accounts"].get(account)
    if not a:
        return []
    t, env = REGISTRY[a["tool"]], os.environ if env is None else env
    return [a["tool"], real(a.get("dir") or env.get(t.home_env) or t.default_home), a.get("email") or ""]


def target(cfg: dict, context: str, also: str | None, used: dict, item: str) -> str | None:
    """The account an automatic hop through the auto entry `item` may use. An account this run already used for that tool
    is the only candidate for it: if it is gone or not allowed here, nothing is, never another account of the same service."""
    if also and item not in cfg["contexts"][also]["auto"]:
        return None
    tool = cfg["accounts"][item]["tool"]
    name = used.get(tool, item)
    if name != item:
        a = cfg["accounts"].get(name)
        if not a or a["tool"] != tool:
            return None
        for c in (context, also):  # A context that lists no accounts restricts none.
            if c and cfg["contexts"][c]["accounts"] and name not in cfg["contexts"][c]["accounts"] + cfg["contexts"][c]["auto"]:
                return None
    return name


def stops(cfg: dict, context: str | None, account: str, model: str, used: dict, also: str | None = None, ceiling: int | None = None):
    """Allowed stops with room, in the user's order. Never another account of the same tool.

    used maps each tool to the account this run started with, so coming back through another tool
    returns to the original account only. context belongs to the folder the run started in. If the session
    moved to a folder of another context (also), only stops allowed by both are considered.
    """
    cache, ceiling = read_json(CACHE, {}) or {}, ceiling or cfg["switch"]
    if account not in cfg["accounts"]:  # Removed from the config while the run goes on.
        return
    tool = cfg["accounts"][account]["tool"]
    for item in cfg["contexts"][context]["auto"] if context else ["model"]:
        if item == "model":
            opt = _same_account(cfg, account, model, cache, ceiling)
        else:
            name = None if cfg["accounts"][item]["tool"] == tool else target(cfg, context, also, used, item)
            opt = name and _account(cfg, name, cache, ceiling, "tool", _hand_over(cfg, name))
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
    names = _others(cfg, context, account)
    out += [_account(cfg, n, cache, 98, "tool", _hand_over(cfg, n)) for n in names if accs[n]["tool"] != tool]
    same = [_account(cfg, n, cache, 98, "account", L("Continue with another account, %s") % n) for n in names if accs[n]["tool"] == tool]
    return [o for o in out if o] + sorted((o for o in same if o), key=lambda o: o["used"])


def _others(cfg: dict, context: str | None, account: str | None) -> list[str]:
    """The accounts a person may continue with from this one."""
    allowed = cfg["contexts"][context]["accounts"] if context else list(cfg["accounts"])
    if context:
        allowed = list(dict.fromkeys(allowed + [x for x in cfg["contexts"][context]["auto"] if x != "model"]))
    return [n for n in allowed if n != account]


def why_no_options(cfg: dict, context: str | None, account: str | None, model: str = "") -> str:
    """What to say when manual_options() is empty: no room is only claimed where it was looked up."""
    cache, names = read_json(CACHE, {}) or {}, _others(cfg, context, account)
    fb = account and cfg["fallback_model"].get(cfg["accounts"][account]["tool"])
    pool = names + ([account] if fb and fb.lower() not in (model or "").lower() else [])

    def known(n):
        u = usage(n, cache)
        return u if u and not u["failed"] and u["age"] < STALE and u["main"] is not None else None

    def full(n):
        u = known(n)
        return is_blocked(n) or bool(u) and u["main"] >= 98
    asked = pool or ([account] if account else [])
    unknown = [n for n in asked if not known(n)]
    if unknown:
        return L("Could not look up usage for %s, so limithop cannot tell whether there is room. See limithop status.") % ", ".join(unknown)
    if any(map(full, asked)) or (fb and account in pool and is_blocked(account, fb)):
        return L("Nothing has room right now. See reset times with limithop status.")
    if not pool:
        return L("There is no other model or tool to continue with here. Install another tool, or set `fallback_model`.")
    why = [tool_of(cfg, n).ready(cfg["accounts"][n]) for n in names]
    return " ".join(filter(None, why)) or L("Nothing has room right now. See reset times with limithop status.")


# ---------- session state and handoff memo ----------

def session_file(tool: str, sid: str) -> Path:
    return SESSIONS / ("%s-%s.json" % (tool, re.sub(r"[^\w-]", "", sid)))


def mask(s: str) -> str:
    """Hide secrets, and drop control characters and lone surrogates: the result is shown and written as UTF-8."""
    hidden = L("[hidden]")
    s = _CONTROL.sub("", _ESCAPES.sub("", s.encode("utf-8", "replace").decode("utf-8"))).replace(hidden, _MARK)
    for name, pattern in MASKS:
        s = re.sub(pattern, _hide_if_secretive if name == "spaced" else _hide, s)
    return s.replace(_MARK, hidden)


def _head(s: str, keep: int) -> str:
    """The first `keep` characters of s, masked, without going through all of a huge text."""
    if len(s) <= MASK_LIMIT:
        return mask(s)[:keep]
    # What was cut at the limit may be half a secret that no step recognises. It is at the end of the result: drop that
    # end, since hiding long parts before it can pull it forward into what is kept.
    return mask(s[:MASK_LIMIT])[:-1000][:keep]


def _git(cwd: str, deadline: float, *args: str) -> tuple[int, str]:
    """(exit code, output), code -1 if it did not run. Reading must not change the repository or start its programs."""
    left = deadline - time.monotonic()
    if left <= 0:
        return -1, ""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, "-C", cwd, *args],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=left,
                           env=dict(os.environ, GIT_ALLOW_PROTOCOL="none", GIT_NO_LAZY_FETCH="1"))  # Never fetch.
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return r.returncode, r.stdout.strip()


def _git_parts(cwd: str) -> list[str]:
    """The "Files" section of a memo, masked. Empty outside a repository."""
    deadline = time.monotonic() + GIT_SECONDS
    if _git(cwd, deadline, "rev-parse", "--is-inside-work-tree")[0]:
        return []
    # status runs the clean filters the repository names, and git-lfs runs the extensions it names. Those of the user's
    # own config are fine.
    code, found = _git(cwd, deadline, "config", "--show-scope", "--name-only", "--get-regexp", r"^(filter\..*\.(clean|process)|lfs\.extension\..*)$")
    if code not in (0, 1):  # Old git, or out of time.
        status = L("Not listed: this repository could not be checked safely.")
    elif any(x.startswith(("local", "worktree")) for x in found.splitlines()):
        status = L("Not listed: this repository has filters of its own.")
    else:
        status = None
    branch = _git(cwd, deadline, "branch", "--show-current")[1]
    if status is None:  # Submodules have their own config, so do not look inside them.
        status = _head(_git(cwd, deadline, "status", "--short", "--ignore-submodules=dirty")[1], 3000) or L("no changes")
    log = _git(cwd, deadline, "log", "--no-show-signature", "--oneline", "-5")[1]  # log.showSignature runs gpg.program.
    return [L("## Files"), L("Branch: %s") % mask(branch), "```\n%s\n```" % status, "```\n%s\n```" % mask(log)]


def write_handoff(cfg: dict, tool, cwd: str, sid: str, transcript: str, reason: str, home: str | None = None, ctx: str | None = None) -> Path:
    """home is the folder the run started in; it decides which context the memo belongs to, unless ctx names it."""
    r = tool.read(transcript)
    ctx = ctx or context_of(cfg, home or cwd)
    base = cfg["handoff_dir"].replace("{context}", ctx) if ctx else str(STATE_DIR / "handoff/unknown")
    folder = Path(os.path.expanduser(base))
    chain, own = (folder, *folder.parents), STATE_DIR / "handoff"
    # Only what limithop makes is made private. A folder the user already has (handoff_dir may name any) keeps its mode.
    ours = [p for p in chain if not p.exists() or (p == own or own in p.parents) and not p.is_symlink()]
    folder.mkdir(parents=True, exist_ok=True)
    for p in ours:
        os.chmod(p, 0o700)
    name = re.sub(r"[^\w.-]+", "-", os.path.basename(cwd.rstrip("/"))) or "root"
    path = folder / ("%s-%s.md" % (name, re.sub(r"[^\w-]", "", sid)[:13]))
    parts = [L("# Handoff: %s") % name,
             L("- Saved: %s (%s)\n- Previous tool: %s\n- Folder: %s\n- Session: %s\n- Full transcript: %s") % (
                 time.strftime("%Y-%m-%d %H:%M"), mask(reason), tool.name, cwd, sid, transcript),
             L("This memo was extracted by a script. The requests are the user's words. The answers are from the previous AI: check them against the current files."),
             L("## User requests (oldest first)")] + ["- " + _head(a, 700).replace("\n", "\n  ") for a in r["asks"][-8:]]
    parts += [L("## Last answers (work in progress and what is left)")] + [_head(s, 2500) for s in r["says"][-3:]]
    parts += _git_parts(cwd)
    fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".", suffix=".tmp")  # 0600, and a name nobody can plant.
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
            f.write(_CONTROL.sub("", "\n\n".join(parts)) + "\n")
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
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
            out.append({"tool": tname, "sid": sid, "transcript": path, "last": _head(r["asks"][-1], 200).replace("\n", " ")[:60], "model": r["model"],
                        "at": os.path.getmtime(path), "account": st.get("account"), "blocked": bool(st.get("blocked"))})
            if len(out) == 8:
                break
    return sorted(out, key=lambda s: not s["blocked"])
