"""The one line limithop adds to the user's shell file, so that account names become commands. Every other byte stays.
When in doubt it writes nothing and says why, so that the user can add the line by hand."""
from __future__ import annotations

import contextlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path

from . import install
from .i18n import L
from .base import HOME, STATE_DIR, read_json, write_json

try:
    import fcntl
except ImportError:  # Windows has no shell file for us to write.
    fcntl = None

RECORD = STATE_DIR / "shell.json"  # {file: what init wrote there}: uninstall undoes only that.
OLD = 'eval "$(limithop shell-init)"'  # Documented up to 0.1.1.
BARE = 'eval "$(PYTHONPATH= limithop shell-init)"'  # Documented now: as good as ours while limithop is on PATH.
FILES = {"zsh": (".zshrc", ".zprofile", ".zshenv", ".zlogin"), "bash": (".bashrc", ".bash_profile", ".bash_login", ".profile")}
# A line that starts like this at top level ends the shell, or the file, before whatever comes after it.
LEAVES = re.compile(rb"(?:return|exit|logout)(?![\w=(-])|exec[ \t]+(?![0-9]*[<>&{])[^\s#;]")
# Keywords and builtins of sh, bash and zsh. A function of such a name breaks the shell or the file that defines it.
WORDS = frozenset("""alias autoload bg bind bindkey break builtin bye caller case cd chdir command compadd comparguments compcall compctl
compdescribe compfiles compgen compgroups complete compopt compquote compset comptags comptry compvalues continue coproc declare dirs
disable disown do done echo echotc echoti elif else emulate enable end esac eval exec exit export false fc fg fi float for foreach
function functions getln getopts hash help history if in integer jobs kill let limit local log logout mapfile nocorrect noglob popd print
printf private pushd pushln pwd r read readarray readonly rehash repeat return sched select set setopt shift shopt source suspend test
then time times trap true ttyctl type typeset ulimit umask unalias unfunction unhash unlimit unset unsetopt until vared wait whence
where which while zcompile zformat zle zmodload zparseopts zregexparse zstyle""".split())


LEAVE_LINES, LEAVE_SECONDS = 200, 5  # How many return, exit or exec lines are looked at, and for how long.
TEMP = ".limithop-tmp."  # Between a file's name and the random end of our temporary copy of it.


class Refused(Exception):
    """Why a file is left as it is."""


def words() -> list[str]:
    """This limithop by its full path: ~/.local/bin need not be on PATH when the shell file is read."""
    start = install.invocation()
    if len(start) == 1:
        return start
    # The console script: the one that runs now, else (the menu bar runs python -m) the one of this environment.
    user = "osx_framework_user" if sysconfig.get_config_var("PYTHONFRAMEWORK") else "posix_user"
    scripts = [os.path.abspath(sys.argv[0]), *(os.path.join(sysconfig.get_path("scripts", *s), "limithop") for s in ((), (user,)))]
    script = next((p for p in scripts if os.path.basename(p) == "limithop" and os.path.isfile(p)), None)
    if not script:
        return start
    # A package: prefer the public link of uv or pipx, which an upgrade keeps, over the script inside its environment.
    for p in (str(HOME / ".local/bin/limithop"), shutil.which("limithop")):
        if p and os.path.realpath(p) == os.path.realpath(script):
            return [os.path.abspath(p)]
    return [script]


def line() -> str:
    """Silent once limithop is removed or moved."""
    w = words()
    program = w[w.index("-I") - 1] if "-I" in w else w[0]
    return 'if [ -x %s ]; then eval "$(PYTHONPATH= %s shell-init)"; fi' % (shlex.quote(program), " ".join(map(shlex.quote, w)))


def shell() -> str:
    return os.path.basename(os.environ.get("SHELL", ""))


def target() -> Path | None:
    """The file of the user's shell that a new terminal reads, or None for a shell limithop cannot set up."""
    if os.name == "nt":
        return None
    if shell() == "zsh":
        return Path(os.environ.get("ZDOTDIR") or HOME) / ".zshrc"
    if shell() != "bash":
        return None
    if sys.platform != "darwin":
        return HOME / ".bashrc"
    # macOS starts login shells, which read only the first of these. Creating one would hide a later one.
    return next((HOME / f for f in FILES["bash"][1:] if (HOME / f).exists()), HOME / ".bash_profile")


def _read(path) -> bytes:
    """Only a file that is not there is empty. Anything else that cannot be read must not be written over."""
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return b""


def _text(raw: bytes) -> str:
    return os.fsdecode(raw.rstrip(b"\r\n"))


def _mentions(text: str) -> bool:
    return not text.lstrip().startswith("#") and "limithop" in text and "shell-init" in text


def _records() -> dict:
    data = read_json(RECORD, {})
    return {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("line"), str)} if isinstance(data, dict) else {}


def _sources(data: bytes, name: str) -> bool:
    return bool(re.search(rb"^[ \t]*(?:[^#\n]*(?:&&|\|\||;|\bthen\b)[ \t]*)?(?:\.|source)[ \t]+[^\n#;]*" + re.escape(os.fsencode(name)) + rb"(?![\w.-])", data, re.M))


def _files(main: Path, kind: str) -> list[Path]:
    """The files a new terminal reads, the one init writes to first."""
    if kind == "zsh":  # Login files are read by every new terminal on macOS only.
        names = (".zshenv", ".zprofile", ".zlogin") if sys.platform == "darwin" else (".zshenv",)
        return [main, *(main.parent / n for n in names)]
    out, queue = [main], [main]
    while queue:  # bash reads another of its files only when one it reads says so.
        data = _read(queue.pop())
        for f in (HOME / n for n in FILES["bash"]):
            if f not in out and _sources(data, f.name):
                out.append(f)
                queue.append(f)
    return out


def _parses(kind: str, data: bytes) -> bool:
    """What `zsh -n` or `bash -n` says. It reads the text without running it."""
    exe = os.environ.get("SHELL", "")
    exe = exe if os.path.basename(exe) == kind and os.access(exe, os.X_OK) else shutil.which(kind)
    if not exe:
        raise Refused(L("%s is needed to check it and was not found") % kind)
    env = {k: v for k, v in os.environ.items() if k not in ("BASH_ENV", "ENV")}
    try:
        return not subprocess.run([exe, *(["-f"] if kind == "zsh" else ["--norc", "--noprofile"]), "-n"], input=data,
                                  capture_output=True, timeout=10, env=env).returncode
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(L("%s could not check it (%s)") % (kind, e))


def _unreached(kind: str, before: bytes) -> str:
    """Why a line that follows this text would not run as a command of its own, or ""."""
    # A stray ")" is a syntax error after complete commands, and plain text inside an open here-document.
    if before.strip() and _parses(kind, before + b"\n)\n"):
        return L("a here-document is still open there")
    lines = before.splitlines(True)
    leaving = [i for i, raw in enumerate(lines) if LEAVES.match(raw)]
    end = time.monotonic() + LEAVE_SECONDS
    for i in leaving[:LEAVE_LINES]:
        if time.monotonic() > end:
            break
        head = b"".join(lines[:i])
        if _parses(kind, head) and not (head.strip() and _parses(kind, head + b"\n)\n")):  # Not inside a block.
            return L("line %d leaves the shell before the end (return, exit or exec)") % (i + 1)
    else:
        if len(leaving) <= LEAVE_LINES:
            return ""
    return L("it has too many return, exit or exec lines to check")


def _unfinished(data: bytes) -> bool:
    """Whether text added at the end would join the last line or command."""
    code = [x for x in data.splitlines() if x.strip() and not x.lstrip().startswith(b"#")]
    if code and re.sub(rb"\s#.*", b"", code[-1]).rstrip().endswith((b"&&", b"|")):  # zsh -n lets these pass.
        return True
    if data.endswith(b"\r\n"):
        return False
    last = data[:-1] if data.endswith(b"\n") else data
    return last.endswith(b"\r") or (len(last) - len(last.rstrip(b"\\"))) % 2 == 1


def _writable(path) -> None:
    try:
        st = os.stat(os.path.realpath(path))
    except FileNotFoundError:
        return
    if st.st_uid != os.getuid():
        raise Refused(L("it belongs to another user"))
    flags = getattr(stat, "UF_IMMUTABLE", 0) | getattr(stat, "UF_APPEND", 0)
    if not os.access(os.path.realpath(path), os.R_OK | os.W_OK) or getattr(st, "st_flags", 0) & flags:
        raise Refused(L("no permission"))


def _swap(lines: list, i: int, new: bytes) -> None:
    """Put new in place of the text of line i. Its indentation and line end stay."""
    body = lines[i].rstrip(b"\r\n")
    lines[i] = body[:len(body) - len(body.lstrip())] + new + lines[i][len(body):]


def plan() -> dict | None:
    """What is there and what init would change. None for an unknown shell.
    state: "current", "other" (hand-written, left alone), "old" or "missing". why: the reason nothing will be written.
    edits: {file: (the bytes read, the new bytes)}."""
    main = target()
    if not main:
        return None
    p = {"line": line(), "file": main, "state": "missing", "why": "", "verb": "", "edits": {}, "record": {}, "other": []}
    try:
        _plan(p, main, shell())
    except OSError as e:
        p.update(why=L("it cannot be read (%s)") % (e.strerror or e), edits={})
    except Refused as e:
        p.update(why=str(e), edits={})
    return p


def _plan(p: dict, main: Path, kind: str) -> None:
    want, record = p["line"], _records()
    ours = {OLD, *(r["line"].strip() for r in record.values())}
    on_path = bool(shutil.which("limithop"))
    files, found = {}, []  # real path: (file, lines, bytes); (kind of line, real path, line number)
    for f in _files(main, kind):
        real = os.path.realpath(f)
        if real in files:
            continue
        raw = _read(f)
        files[real] = (f, raw.splitlines(True), raw)
        for i, one in enumerate(files[real][1]):
            text = _text(one)
            if _mentions(text):
                text = text.strip()
                is_ = "current" if text == want or text == BARE and on_path else "old" if text in ours or text == BARE else "other"
                found.append((is_, real, i))
    kinds = {k for k, _, _ in found}
    state = p["state"] = next((k for k in ("current", "other", "old") if k in kinds), "missing")
    p["other"] = [_text(files[real][1][i]).strip() for k, real, i in found if k == "other"]
    if kind == "zsh" and not os.environ.get("ZDOTDIR") and re.search(rb"^[^#\n]*\bZDOTDIR=", _read(HOME / ".zshenv"), re.M):
        raise Refused(L("~/.zshenv sets ZDOTDIR, so zsh may not read this file"))
    first = os.path.realpath(main)

    def reach(real, i):
        return _unreached(kind, b"".join(files[real][1][:i])) if real == first else ""
    if state == "current":
        reasons = [reach(real, i) for k, real, i in found if k == "current"]
        if all(reasons):
            raise Refused(reasons[0])
    olds = [(real, i) for k, real, i in found if k == "old"]
    changed = {}  # real path: new lines
    if state == "old":
        (real, i), olds = olds[0], olds[1:]
        why = _unreached(kind, b"".join(files[real][1][:i]))
        if why:
            raise Refused(why)
        f, lines, _ = files[real]
        before = _text(lines[i])
        lines = changed[real] = list(lines)
        _swap(lines, i, os.fsencode(want))
        was = record.get(str(f), {})
        kept = was if was.get("line", "").strip() == before.strip() else {}  # A line init appended stays one.
        p["verb"] = "replace"
        p["record"][str(f)] = {"line": _text(lines[i]), "shell": kind, "appended": bool(kept.get("appended")),
                               "lead": bool(kept.get("lead")), "created": bool(kept.get("created"))}
    elif state == "missing":
        f, lines, raw = files[first]
        if _unfinished(raw):
            raise Refused(L("it ends in the middle of a line or command (a trailing backslash, &&, | or carriage return)"))
        if not _parses(kind, raw):
            raise Refused(L("%s -n finds a syntax error in it") % kind)
        why = _unreached(kind, raw)
        if why:
            raise Refused(why)
        lead = bool(raw) and not raw.endswith(b"\n")
        changed[first] = [*lines, (b"\n" if lead else b"") + os.fsencode(want) + b"\n"]
        p["verb"] = "add"
        p["record"][str(f)] = {"line": want, "shell": kind, "appended": True, "lead": lead, "created": not os.path.exists(first)}
    if state in ("current", "old"):  # An old line beside a current one would load the old form again.
        for real, i in olds:
            if _unreached(kind, b"".join(files[real][1][:i])):
                continue  # It may be text of a here-document, and it does not run anyway.
            lines = changed.setdefault(real, list(files[real][1]))
            _swap(lines, i, b":")  # Not deleted: it may be all there is in a block.
            p["verb"] = p["verb"] or "remove"
    for real, lines in changed.items():
        f, _, raw = files[real]
        new = b"".join(lines)
        _writable(f)
        if not _parses(kind, raw):
            raise Refused(L("%s -n finds a syntax error in it") % kind)
        if not _parses(kind, new):
            raise Refused(L("the result would not pass %s -n") % kind)
        p["edits"][f] = (raw, new)


def _clone(source: Path, to: str) -> None:
    """A copy with the permissions, extended attributes and ACL of the source."""
    if sys.platform != "darwin":
        shutil.copy2(source, to)  # On Linux this covers extended attributes, where ACLs are kept.
        with contextlib.suppress(OSError):
            os.chown(to, -1, os.stat(source).st_gid)
    elif subprocess.run(["/bin/cp", "-p", str(source), to], capture_output=True, timeout=30).returncode:
        raise OSError(0, L("its attributes could not be kept"))


def _write(path: Path, old: bytes, new: bytes) -> None:
    """Through links, after a backup, in one step, and only over the bytes that were read. Raises OSError."""
    real = Path(os.path.realpath(path))
    try:
        _writable(real)
    except Refused as e:
        raise OSError(0, str(e))
    exists = real.exists()
    if exists:
        install.backup(real, "shell")
    real.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(real.parent), prefix="." + real.name + TEMP)
    os.close(fd)
    try:  # Writing into a clone keeps what belongs to the file, and renaming it keeps the change atomic.
        if exists:
            _clone(real, tmp)
        with open(tmp, "wb") as f:
            f.write(new)
        if not exists:
            os.chmod(tmp, 0o644)
        if _read(real) != old:
            raise OSError(0, L("it changed meanwhile"))
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _lock():
    """One limithop at a time on the shell file and its record."""
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(STATE_DIR / "shell.lock", "w") as f:
        if fcntl:
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _sweep(path) -> None:
    """Remove the copy a killed write left next to the file. Only under the lock, so none of them is in use."""
    real = Path(os.path.realpath(path))
    ours = re.compile(re.escape("." + real.name + TEMP) + "[a-z0-9_]{8}")
    with contextlib.suppress(OSError):
        for f in real.parent.iterdir():
            st = f.lstat()
            if ours.fullmatch(f.name) and stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                f.unlink()


def update() -> tuple[dict | None, list[str], bool]:
    """Plan and apply as one, so that two inits at once cannot undo each other. (plan, messages, whether the line is in place)"""
    try:
        with _lock():
            p = plan()
            if not p:
                return None, [], False
            for f in {p["file"], *p["edits"]}:
                _sweep(f)
            return (p, *apply(p))
    except OSError as e:
        return plan(), [L("Could not write (%s): %s") % (e.strerror or e, STATE_DIR)], False


def apply(p: dict) -> tuple[list[str], bool]:
    """(messages, whether the line is in place now)"""
    if p["why"]:
        return [], False
    done, ok = [], p["state"] != "other"
    for f, (old, new) in p["edits"].items():
        before, entry = _records(), p["record"].get(str(f))
        try:
            if entry:  # First: a line without a record would stay behind after uninstall.
                write_json(RECORD, dict(before, **{str(f): entry}))
            _write(f, old, new)
        except OSError as e:
            done.append(L("Could not write (%s): %s") % (e.strerror or e, f))
            ok = False
            if entry:  # The record stays if the line got there all the same.
                with contextlib.suppress(OSError):
                    there = os.fsencode(entry["line"]) in [one.rstrip(b"\r\n") for one in _read(f).splitlines(True)]
                    known = before.get(str(f), {}).get("line") == entry["line"]
                    write_json(RECORD, dict(before, **{str(f): entry}) if there and not known else before)
            continue
        done.append(L("Shell file updated: %s") % f)
    return done, ok


def _without(raw: bytes, r: dict) -> list[tuple[bytes, bool]]:
    """The file without what init wrote, best first: (new bytes, whether the line was only turned off). Empty if that line
    is not there as written."""
    lines, want = raw.splitlines(True), os.fsencode(r["line"])
    i = next((i for i, one in enumerate(lines) if one.rstrip(b"\r\n") == want), None)
    if i is None:
        return []
    turned_off = list(lines)
    _swap(turned_off, i, b":")
    out = [(b"".join(turned_off), True)]
    # Only a line init appended goes altogether, and not where that would join the lines around it.
    if r.get("appended") and not _unfinished(b"".join(lines[:i])):
        rest = lines[:i] + lines[i + 1:]
        if r.get("lead") and i == len(rest) and i and rest[-1].endswith(b"\n"):
            rest[-1] = rest[-1][:-1]  # The newline init had to add before its line.
        out.insert(0, (b"".join(rest), False))
    return out


def remove() -> tuple[list[str], bool]:
    """Undo exactly what init wrote. Returns (messages, whether a limithop line is left for the user to remove)."""
    try:
        with _lock():
            return _remove()
    except OSError as e:
        return [L("Could not write (%s): %s") % (e.strerror or e, STATE_DIR)], True


def _remove() -> tuple[list[str], bool]:
    record, done, kept = _records(), [], {}
    for name, r in record.items():
        _sweep(name)
        try:
            raw = _read(name)
            choices = _without(raw, r)
            if not choices:
                continue
            kind = r.get("shell") if r.get("shell") in FILES else "bash"
            new, off = next((c for c in choices if _parses(kind, c[0])), (None, False)) if _parses(kind, raw) else (None, False)
            if new is None:
                raise Refused(L("the result would not pass %s -n") % kind)
            if not new and r.get("created") and not os.path.islink(name):
                _writable(name)
                os.unlink(name)
            else:
                _write(Path(name), raw, new)
        except (OSError, Refused) as e:
            done.append(L("Could not write (%s): %s") % (getattr(e, "strerror", None) or e, name))
            kept[name] = r
            continue
        done.append((L("Shell line turned off: %s") if off else L("Shell line removed: %s")) % name)
    if record:
        try:
            write_json(RECORD, kept)
        except OSError:
            pass  # A stale entry matches nothing.
    places = [HOME / n for names in FILES.values() for n in names] + [Path(n) for n in record]
    if os.environ.get("ZDOTDIR"):
        places += [Path(os.environ["ZDOTDIR"]) / n for n in FILES["zsh"]]
    left = False
    for f in places:
        with contextlib.suppress(OSError):
            left = left or any(_mentions(_text(one)) for one in _read(f).splitlines(True))
    return done, left
