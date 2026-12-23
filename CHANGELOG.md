# Changelog

## Unreleased

- macOS menu bar: open a new session of an account in iTerm2, Terminal, Herdr or your own app, in one of its recent folders (`limithop open`, settings `launcher` and `launchers`).
- `limithop next`: the handoff memo is saved under the context you pick in the menu, not under `unknown`.
- `limithop next`: the new session is no longer told the work was interrupted. It continues what is left, or reports where things stand.

## 0.1.1

- Menu bar: `menubar` setting shows the logo, the numbers or both, with a menu entry to switch.
- Agent guide (`docs/agents.md`): a link you paste into your agent to have it set up limithop. It asks before hops to another company's tool, before editing your shell file and before adding the MCP server, and covers more than one account per tool.
- Logo.
- Asking for a hop in the chat was tried from Codex to Claude Code with the real tools.

## 0.1.0

- First release: hop before the limit to another model, Codex or agy; handoff memo; countdown and return on failure.
- MCP server with `usage`, `sessions`, `handoff` and `hop`.
- macOS menu bar and Windows tray.
