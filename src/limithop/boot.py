"""What bin/limithop and the background refresh run first: pick where compiled modules are cached, then start.

Apple's Python ships no compiled standard library, and isolated mode drops the cache location it usually gets.
Python runs what it finds in a cache, so it has to be a folder that no other user can write to or replace.
Import only what Python has loaded at startup here: anything else would be read before that is checked.
"""
import os
import stat
import sys

# For `python -I -c` with the folder that holds the package as the first argument.
CODE = "import sys; p = sys.argv.pop(1); p in sys.path or sys.path.insert(0, p); from limithop.boot import start; sys.exit(start())"


def private_cache(home, create=True):
    """home/.local/state/limithop/pycache, or None if it cannot be trusted. Never anywhere else."""
    if not home or not os.path.isabs(home) or not hasattr(os, "getuid"):
        return None
    path = os.path.join(home, ".local", "state", "limithop", "pycache")
    try:
        if os.stat(home).st_uid != os.getuid():  # sudo can keep HOME: leave no folders of root behind.
            return None
        if create:
            os.makedirs(os.path.dirname(os.path.dirname(path)), exist_ok=True)
            for p in (os.path.dirname(path), path):
                try:
                    os.mkdir(p, 0o700)
                except FileExistsError:  # Also when another start has just made it.
                    pass
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return None
        uid, real = os.getuid(), os.path.realpath(path)  # Use the resolved path, so no link on the way matters later.
        st = os.lstat(real)
        # Closed to others altogether: folders Python makes inside follow the umask.
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or st.st_mode & 0o077 or not os.access(real, os.W_OK):
            return None
        p = real
        while os.path.dirname(p) != p:
            p = os.path.dirname(p)
            st = os.lstat(p)
            # A sticky folder such as /tmp is fine: others cannot rename or remove what is not theirs.
            if st.st_uid not in (0, uid) or st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
                return None
    except OSError:
        return None
    return real


def survive_damage():
    """Python rebuilds a cached file whose header is wrong, but one with a damaged body (full disk, size limit)
    fails at every start. Delete such a file and compile again. Raises if this Python has no such internals.
    """
    from _frozen_importlib_external import SourceFileLoader, cache_from_source  # In memory, not from the cache.
    load, _, _ = SourceFileLoader.get_code, SourceFileLoader.get_data, SourceFileLoader.source_to_code

    def get_code(self, name):
        try:
            return load(self, name)
        except Exception:  # Damage ends in many ways: EOFError, ValueError, TypeError, ImportError, SystemError.
            path = self.get_filename(name)
            try:
                os.unlink(cache_from_source(path))
            except OSError:
                pass
            return self.source_to_code(self.get_data(path), path)  # A fault in the source shows up again here.
    SourceFileLoader.get_code = get_code


def start():
    cache = private_cache(os.environ.get("HOME"))
    if cache:  # Otherwise stay with -B: slower, and nothing is written.
        try:
            survive_damage()
            sys.pycache_prefix, sys.dont_write_bytecode = cache, False
        except (ImportError, AttributeError):  # Better slow than unprotected.
            pass
    from limithop.cli import main
    return main()
