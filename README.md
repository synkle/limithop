<p align="center"><img src="docs/logo.svg" width="96" alt="limithop logo"></p>

# limithop

**Your coding agent is at 91%. limithop moves your next prompt to another model, Codex or Antigravity before you hit the wall.**

By default it only switches to a fallback model on the same Claude account, which helps when only the limit of a model other than Opus is nearly full. When the account's overall limit is nearly full, it can only hop if you allowed another tool, such as Codex or agy.

[![test](https://github.com/synkle/limithop/actions/workflows/test.yml/badge.svg)](https://github.com/synkle/limithop/actions/workflows/test.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

English | [한국어](README.ko.md)

![Recording: a prompt typed in Claude Code moves to Codex, which reads the memo and continues](docs/demo.svg)

<sub>A real session, with waiting time shortened. The switch threshold was lowered to 80% for the recording, because this account was at 84%.</sub>

Getting blocked in the middle of a task costs more than the wait: you re-explain everything to the next tool. limithop watches the usage limits of Claude Code, Codex and Antigravity CLI (`agy`) and hops while there is still room.

- **Before the limit, not after.** At 80% it warns. At 90% your next prompt goes to an allowed place with room; if there is none, a memo is saved and you stay. A running answer is never cut off.
- **Your prompt comes along.** The new session starts with what you just typed, plus a memo of your recent requests, the last answers and the git state.
- **Same chat when possible.** Moving to another model on the same account resumes the same conversation.
- **You stay in control.** A 10 second countdown: Enter hops now, `n` cancels. If the next tool fails to start, you return to the original session with your prompt.
- **Or just ask.** With the MCP server, say "hand this to Codex" or "how much is left?" in the chat.
- **All limits at a glance** in the macOS menu bar or the Windows tray.
- **Small and local.** Python standard library only, no background service, no telemetry. It never copies the tools' login passwords or tokens. If you set `email` for a Claude account, it reads the signed-in address to check it.

## Install

**Let your agent do it.** Paste this into Claude Code, Codex or agy:

```text
Read https://raw.githubusercontent.com/synkle/limithop/main/docs/agents.md and set up limithop on this computer by following it.
```

It asks you before allowing hops to another company's tool and before adding the MCP server. To do it yourself:

macOS and Linux, Python 3.9 or later. On Windows, see [the Windows guide](docs/windows.md).

With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install git+https://github.com/synkle/limithop
limithop init
```

Or from a checkout:

```sh
git clone https://github.com/synkle/limithop ~/limithop
~/limithop/install.sh
```

Then add this line to `~/.zshrc` or `~/.bashrc` and open a new terminal:

```sh
eval "$(PYTHONPATH= limithop shell-init)"
```

Now use `claude`, `codex` and `agy` as before. Hopping works in sessions started through these commands; `command claude` skips limithop.

**Codex users:** open `codex`, look at the limithop hooks in `/hooks` and trust them. Codex does not run new hooks until you do.

Check the setup with `limithop doctor`. To update, use `uv tool upgrade limithop`, `pipx upgrade limithop` or `git pull` in the checkout, then open a new terminal and restart open sessions. **Coming from 0.1.1 or earlier with uv, pipx or pip,** also run `limithop init` again, `limithop mcp install` if you use the MCP server, replace the line above in your shell file and, if you use Codex, trust the hooks in `/hooks` again.

Undo the setup with `limithop uninstall`: your other hooks stay, and the original files are in `~/.local/state/limithop/backup`.

## Ask in the chat (MCP)

```sh
limithop mcp install
```

This registers a local MCP server with Claude Code, Codex and agy, once per profile. New sessions can then do this:

| You say | Tool |
|---|---|
| "How much of my limits is left?" | `usage` |
| "Hand this to Codex and finish the tests" | `hop` |
| "What was I doing here in Claude?" | `sessions` |
| "Pick up that session" | `handoff` |

A hop starts when the current answer ends, with the same countdown. The agent can only choose stops you allowed and cannot change settings. `hop` needs a session started through limithop; the other three work anywhere. Your tool may ask you to allow the call first, as it does for any MCP tool.

For any other MCP client, use the command `limithop` with the argument `mcp`. `limithop mcp remove` undoes the registration.

## Where it hops

Out of the box limithop only switches to another **model on the same account**. By default it does this on its own for Claude Code only (to `opus`, setting `fallback_model`), only if the session is not on that model already and only while both the account's overall limit and that model's own limit have room. Hopping to another tool sends your work to another company, so you turn that on per context, either during `init` or later:

```sh
limithop config set auto.work.codex on
```

A context is a set of folders, such as work or personal, with its own accounts and its own allowed stops. Folders outside every context never hop to another tool.

| When | What happens |
|---|---|
| 80% (`warn`) | One warning |
| 90% (`switch`) | Your next prompt moves to the next allowed stop with room |
| Limit reached | The memo is saved and the interrupted work continues at the next allowed stop with room |
| Nowhere to go | The memo is saved and you stay where you are |

## No account rotation

limithop **never switches between accounts of the same service automatically**, and no setting enables it. Rotating accounts to get around a limit can break the provider's terms. If you have separate accounts, for example for work and personal use, you can pick one yourself with `limithop next`.

## Commands

| Command | |
|---|---|
| `limithop status` | Usage of every account (`--json` for scripts) |
| `limithop next` | Pick a session of this folder and continue it elsewhere |
| `limithop run <account> [-- args]` | What the shell commands call |
| `limithop open <account>` | Open a new session in a terminal app |
| `limithop mcp install`, `mcp remove` | Register the MCP server with your tools, or undo it |
| `limithop config show`, `config set <key> <value>` | Read and change settings |
| `limithop doctor` | Check installation, logins and hooks |

## Menu bar and tray

Both show every account and let you change thresholds and allowed stops.

- **macOS:** install [SwiftBar](https://github.com/swiftbar/SwiftBar) and put an executable file `limithop.5m.sh` in its plugin folder:

  ```sh
  #!/bin/sh
  exec "$HOME/.local/bin/limithop" menubar
  ```

- **Windows:** see [the Windows guide](docs/windows.md).

On macOS each account also has **Open a new session**, with its recent folders. It opens in iTerm2, Herdr or Terminal (pick one under **Open sessions in**), and `limithop open <account> [--cwd <folder>] [--with <app>]` does the same from a shell. To use another terminal, add it to `launchers` as a command with `{cmd}`, `{cwd}` or `{account}`, for example `"wezterm": "wezterm start -- /bin/zsh -lic {cmd}"`; do not put quotes around the placeholders.

## Configuration

`~/.config/limithop/config.json`. See [config.example.json](config.example.json).

| Key | Meaning |
|---|---|
| `accounts` | The name becomes a command. `tool` is `claude`, `codex` or `agy`. Optional: `dir` (separate profile), `email` (Claude only, checks the login), `args` |
| `contexts` | `paths`, the `accounts` used there and `auto`, the ordered list of stops. `"model"` means the fallback model |
| `warn`, `switch`, `countdown` | 80, 90 and 10 by default |
| `auto_switch` | `false` keeps the warnings and memos only |
| `menubar` | What the macOS menu bar shows: `numbers` (default), `logo` or `both` |
| `launcher` | App that opens new sessions: `iterm`, `herdr`, `terminal` or a name in `launchers`. Empty picks the first installed one in that order |
| `launchers` | Your own apps, `{"name": "command with {cmd}"}` |
| `lang` | `en` or `ko` |

A Claude account with its own `dir` shares instructions, settings and chat history with `~/.claude`, and only the login is separate. The MCP servers in `~/.claude.json` are copied to the new profile, with any keys in their settings. Set `"share": false` to keep everything apart.

## Good to know

- Prompts that start with `/`, `!` or `<` and prompts over 100 KB stay where they are. So do prompts with images in Claude Code, if its version tells hooks about them. In Codex and agy limithop cannot see images: the text of such a prompt can move without them, so press `n` in the countdown. The text is then sent again at once in the original session, still without the images, so attach them in your next prompt. If the limit is reached while such a prompt is answered, in any tool, the work can continue elsewhere from the memo's text only.
- Cancelling a hop turns automatic hops off for the rest of that run.
- No automatic hop while Claude Code is in plan mode, or after you tightened permissions in a Claude Code or Codex session that was started with a flag that skips all permission checks (such as `--dangerously-skip-permissions`): a relaunch would lose that restriction. limithop cannot see plan mode in Codex, permissions tightened in sessions started without such a flag, or any of this in agy, so there a hop can still happen. Cancelling a hop restarts the session too, so check the restriction afterwards. If you rely on it, turn automatic hops off with `limithop config set auto_switch off`.
- Permission and folder arguments are kept when the same tool is relaunched and are not carried to another tool. An argument limithop does not know turns hopping off for that run.
- Hopping ends the original session, including anything it was running in the background.
- The memo hides values that look like passwords, tokens or keys, but only in forms it recognizes. Among those it misses: passwords given as command flags (`-pSECRET`), sentences such as "SECRET is the password", unquoted passwords with spaces, later items of a list, default values in code and unknown token formats. The memo also names the full transcript, which is not masked and which the next tool can open. Only your user can read the memo.
- The prompt you are sending goes to the next tool exactly as you typed it.
- Codex and agy may ask you to trust a folder the first time they open it.
- Codex is started with `--no-daemon`, so that its hooks belong to the session.
- Usage is read every 5 minutes through each tool's own usage command, which does not call a model.

## Status

Version 0.1. The automated tests cover hopping, cancelling and returning with stand-in tools. Hops from Claude Code to another model and to Codex were also tried with the real tools, using made-up usage numbers. Asking in the chat was tried with the real tools in two ways: Claude Code to another model, and Codex to Claude Code. Asking inside agy was not. Codex to agy was tried up to agy's folder trust prompt. A hop at a limit that was really reached, and the tray on a Windows desktop, still need reports. [Tell us how it went](https://github.com/synkle/limithop/issues).

To convert or hand over a session yourself, look at [baton](https://github.com/kaseban/baton), [Continuo](https://github.com/yoavf/continuo) and [handoff](https://github.com/TStansel/handoff).

## Contributing

```sh
python3 -m unittest discover -s tests
```

No packages or accounts needed. Tool differences live in `tools.py`, the choice of the next stop in `core.py` (`auto_next`), the session swap in `run.py` and the MCP tools in `mcp.py`. Good first contributions: another agent in `tools.py`, a language next to `ko.py`, or [native Windows hopping](docs/windows.md#porting-hopping-to-native-windows).

MIT licensed. Not affiliated with Anthropic, OpenAI or Google.
