import sys

from .boot import start  # The same start as bin/limithop: MCP, menu items and new sessions of a package come here.

sys.exit(start())
