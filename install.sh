#!/bin/sh
# Install from this checkout: link ~/.local/bin/limithop and start the setup. Update with git pull.
set -eu
root=$(cd "$(dirname "$0")" && pwd)
bin="$HOME/.local/bin"
unset PYTHONEXECUTABLE __PYVENV_LAUNCHER__  # macOS framework Pythons read these even with -I
ok() { [ -x "$1" ] && "$1" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; }
# On a Mac without the command line tools, /usr/bin/python3 only opens an install dialog
sys=/usr/bin/python3
[ "$(uname)" = Darwin ] && ! xcode-select -p >/dev/null 2>&1 && sys=
py=
for c in "${LIMITHOP_PYTHON:-}" "$sys" "$(command -v python3 || true)" /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if [ -n "$c" ] && ok "$c"; then py=$c; break; fi
done
[ -n "$py" ] || { echo "Python 3.9 or later is required." >&2; exit 1; }
echo "$py" > "$root/.python"
mkdir -p "$bin"
if [ -e "$bin/limithop" ] && [ ! -L "$bin/limithop" ]; then
  echo "$bin/limithop already exists and is not a link. Check it, remove it and run this again." >&2; exit 1
fi
ln -sfn "$root/bin/limithop" "$bin/limithop"
case ":$PATH:" in *":$bin:"*) ;; *) echo "Note: $bin is not on your PATH. That is fine once setup has added its line to your shell file; otherwise add the folder yourself." ;; esac
exec "$bin/limithop" init "$@"
