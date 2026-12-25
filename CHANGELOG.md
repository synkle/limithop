# Changelog

## 0.1.2

Security release. How to update:

- **All:** update, open a new terminal, restart open sessions and run `limithop doctor`.
- **uv, pipx or pip:** also run `limithop init` again, `limithop mcp install` if you use the MCP server, and replace the limithop line in your shell file with the one in the README. If you use Codex, trust the limithop hooks in `/hooks` again: their command has changed.
- **Windows tray:** `git pull` in the Windows folder, choose Quit in the tray menu and run `install-tray.ps1` again.

To go back to 0.1.1 with uv, pipx or pip, run its `limithop init` afterwards. 0.1.1 still has the problems listed under Security.

Security:

- limithop no longer loads Python code from the folder it is started in. Affects 0.1.0 and 0.1.1, however they were installed.
- Hooks, the MCP server, menu items and the shell commands also ignore Python environment variables. With uv, pipx or pip, the `limithop` program itself still follows them when it is called directly, without the shell line.
- Handoff memos hide many more kinds of passwords, tokens and keys, also in the git part, and keep ordinary sentences readable. This is still best effort.
- Writing a memo no longer runs programs that a repository names in its git settings, and does not take git's index lock.
- Memo files cannot be prepared in advance by another user, and a `handoff_dir` you chose keeps its permissions.
- Limit names cannot add commands to menu bar items.

Fixed:

- A failure inside limithop no longer ends the session or loses the prompt you were sending.
- No more hops because of a limit that has already reset, and an unknown usage is no longer taken for 0%.
- Changes to the config during a session are followed, and never move a running session to another login.
- Closing the terminal during a hop does not start the tool again.
- Prompts over 100 KB stay where they are.
- `init` and `uninstall` leave hooks of other programs and unfamiliar settings alone, and `doctor` reports a broken settings file.
- `limithop run` no longer adds its own `PYTHONPATH` to the tool it starts.

Changed:

- A config value of the wrong type is now refused, for example `"countdown": "10"`, `"auto_switch": null` or `paths` that is not a list. Until it is fixed there are no warnings or hops; `limithop doctor` names the value. `limithop run` still starts the tool if its account entry is sound.
- `"auto_switch": "off"` as text now means off. It used to count as on.
- If a hop is refused because the config changed during the session, hopping stays off until you restart that session.
- Memos do not list changed files in a repository with git filters of its own (also after `git lfs install --local`) or with a git too old to check for them, nor changes inside submodules.

Also new:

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
