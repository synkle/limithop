<p align="center"><img src="https://raw.githubusercontent.com/synkle/limithop/main/docs/logo.svg" width="96" alt="limithop logo"></p>

# limithop

**Claude Code runs into its usage limit in the middle of a task. limithop carries the task on in Codex or Antigravity, so you do not have to explain it again.**

For people who use Claude Code and also have Codex or Antigravity CLI (`agy`) on the same computer. When 90% of a limit is used, your next prompt moves to the tool you allowed, with a memo of your recent requests, the last answers and the git state. You get a 10 second countdown first: Enter hops now, `n` cancels.

![Recording: a prompt typed in Claude Code moves to Codex, which reads the memo and continues](https://raw.githubusercontent.com/synkle/limithop/main/docs/demo.svg)

<sub>A real session, with waiting time shortened. The switch threshold was lowered to 80% for the recording, because this account was at 84%.</sub>

## Try it now, without waiting for a limit

macOS or Linux with [uv](https://docs.astral.sh/uv/) and Python 3.9 or later. In a project folder where you have used Claude Code or Codex, run:

```sh
uv tool install git+https://github.com/synkle/limithop && limithop init --yes && limithop next
```

Pick a session, then where to continue. You need a second tool, or a Claude session on a model other than Opus.

- **What it changes:** it writes `~/.config/limithop/config.json`, adds hooks to the settings of the tools you have and backs up the files that were there. Your shell file stays as it is, so skip the line it prints for now, and no automatic hop to another tool is turned on. If you set `CLAUDE_CONFIG_DIR`, it also links shared settings into that profile and copies your MCP servers there, with any keys in their settings; uninstalling does not undo that.
- **What it sends:** your work goes nowhere until you pick another tool. That tool then reads the memo and continues unfinished work at once, without a countdown. This counts against its limit, and its company receives your recent requests and a summary of the session. The tool can also open the full transcript, which is not masked.
- **Like it?** Run `limithop init` to choose which tools may take over near a limit and in which folders, then open a new terminal.
- **Not for you?** `limithop uninstall`, then `uv tool uninstall limithop`. Settings, backups and memos stay in `~/.config/limithop` and `~/.local/state/limithop`: delete them yourself when you no longer need the backups.

`command not found: limithop`? Run `uv tool update-shell`, which adds uv's folder to the PATH in your shell file, open a new terminal in the same folder and run `limithop init --yes && limithop next`. No uv? Use [a checkout](#install). No session in the folder yet? Run `claude`, send one prompt, leave with `/exit` and run `limithop next` again.

[![test](https://github.com/synkle/limithop/actions/workflows/test.yml/badge.svg)](https://github.com/synkle/limithop/actions/workflows/test.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/synkle/limithop/blob/main/LICENSE)

English | [한국어](https://github.com/synkle/limithop/blob/main/README.ko.md)

## What you get

- **Before the limit, not after.** At 80% it warns. At 90% your next prompt goes to an allowed place with room; if there is none, a memo is saved and you stay. A running answer is never cut off.
- **Same chat when possible.** Moving to another model on the same account resumes the same conversation. This is all it does on its own until you allow another tool, and it helps when only the limit of a model other than Opus is nearly full.
- **Your prompt is not lost.** If the next tool fails to start, you return to the original session with your prompt.
- **Or just ask.** With the [MCP server](#ask-in-the-chat-mcp), say "hand this to Codex" or "how much is left?" in the chat.
- **All limits at a glance** in the macOS menu bar or the Windows tray.
- **Small and local.** Python standard library only, no background service, no telemetry. It never copies the tools' login passwords or tokens. If you set `email` for a Claude account, it reads the signed-in address to check it.

## Install

**Let your agent do it.** Paste this into Claude Code, Codex or agy:

```text
Read https://raw.githubusercontent.com/synkle/limithop/main/docs/agents.md and set up limithop on this computer by following it.
```

It asks you before allowing hops to another company's tool and before adding the MCP server. To do it yourself:

macOS and Linux, Python 3.9 or later. On Windows, see [the Windows guide](https://github.com/synkle/limithop/blob/main/docs/windows.md).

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

`init` asks as little as it can. If more than one of the tools is installed, it asks once which of them may take over your work, and only if you name one, in which folders. Type names such as `codex, claude` or `all`; Enter means none. With several accounts of one tool, name the one that may take over. Then it lists every file it will change and asks once. Answer `h` to add the hooks but leave your shell file alone.

The last change is one line in your shell file (`~/.zshrc`, or `~/.bashrc`; `~/.bash_profile` or your login file for bash on macOS) that turns the account names into commands: `eval "$(PYTHONPATH= limithop shell-init)"`, written with the full path of `limithop` inside a check that keeps your shell quiet if limithop is removed. If `init` is not sure the line would be safe there, or your shell is another one such as fish, it changes nothing, says why and prints the line for you to add. `limithop init --yes` asks nothing, turns on no other tool and leaves the shell file alone unless you add `--shell`.

Open a new terminal and use `claude`, `codex` and `agy` as before. Hopping works in sessions started through these commands; `command claude` skips limithop. An account named like a shell word, such as `test` or `if`, gets no command: use `limithop run <account>`. Check the setup with `limithop doctor`.

**Codex users:** open `codex`, look at the limithop hooks in `/hooks` and trust them. Codex does not run new hooks until you do, and until then limithop cannot warn or hop from a Codex session (work can still be handed to Codex). After your next prompt there, `limithop doctor` says `Codex hooks: have run`.

## Hop by hand

`limithop next` works at any time, in any terminal, in a folder that has a session. It changes no setting, so there is nothing to set back. Another model on the same account reopens the same chat and waits for you, or carries on at once if that session was stopped by a limit. In a folder you did not name during setup, it may also ask which group of folders this one belongs to. With the [MCP server](#ask-in-the-chat-mcp) you can instead say "hand this to Codex" in the chat, in a session started through limithop and if you allowed Codex for this folder.

**Nothing happens on its own?** Check in `limithop status` that usage has reached 80% for a warning or 90% for a hop, that the session was started with `claude`, `codex` or `agy` in a terminal opened after setup and, for a hop to another tool, that you allowed it in this folder. With no other tool allowed, a hop also needs a Claude session on a model other than Opus and room in the account's overall limit. `limithop doctor` points out a shell line that is not active and Codex hooks that have not run.

## Update and undo

To update, use `uv tool upgrade limithop`, `pipx upgrade limithop` or `git pull` in the checkout, then open a new terminal and restart open sessions. **Coming from 0.1.1 or earlier with uv, pipx or pip,** also run `limithop init` again, which offers to replace the old line in your shell file, run `limithop mcp install` if you use the MCP server and, if you use Codex, trust the hooks in `/hooks` again.

Undo the setup with `limithop uninstall`: it removes the hooks and the shell line that `init` added (a line `init` had replaced is turned off instead and becomes `:`), keeps your other hooks and lines, and names the folder with the original files (`~/.local/state/limithop/backup`). A line you added yourself stays, and it tells you so.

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

Out of the box limithop only switches to another **model on the same account**. By default it does this on its own for Claude Code only (to `opus`, setting `fallback_model`), only if the session is not on that model already and only while both the account's overall limit and that model's own limit have room. Hopping to another tool sends your work to another company, so it is off until you allow it for a context: a set of folders, such as work or personal, with its own accounts and allowed stops. Folders outside every context never hop to another tool on their own.

`init` asks which tools may take over and then in which folders, and calls that context `projects`. A tool you name can take over from any of the others, Claude Code included. It asks again on a later run as long as there is no context. Once there is one, change it with:

```sh
limithop config set auto.projects.codex on
```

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

- **Windows:** see [the Windows guide](https://github.com/synkle/limithop/blob/main/docs/windows.md).

On macOS each account also has **Open a new session**, with its recent folders. It opens in iTerm2, Herdr or Terminal (pick one under **Open sessions in**), and `limithop open <account> [--cwd <folder>] [--with <app>]` does the same from a shell. To use another terminal, add it to `launchers` (see [Configuration](#configuration)).

## Configuration

`~/.config/limithop/config.json`. See [config.example.json](https://github.com/synkle/limithop/blob/main/config.example.json).

| Key | Meaning |
|---|---|
| `accounts` | The name becomes a command. `tool` is `claude`, `codex` or `agy`. Optional: `dir` (separate profile), `email` (Claude only, checks the login), `args` |
| `contexts` | `paths`, the `accounts` used there and `auto`, the ordered list of stops. `"model"` means the fallback model |
| `warn`, `switch`, `countdown` | 80, 90 and 10 by default |
| `auto_switch` | `false` keeps the warnings and memos only |
| `menubar` | What the macOS menu bar shows: `numbers` (default), `logo` or `both` |
| `launcher` | App that opens new sessions: `iterm`, `herdr`, `terminal` or a name in `launchers`. Empty picks the first installed one in that order |
| `launchers` | Your own apps, `{"name": "command with {cmd}"}`, such as `"wezterm": "wezterm start -- /bin/zsh -lic {cmd}"`. Put no quotes around `{cmd}`, `{cwd}` or `{account}` |
| `fallback_model` | The model for `"model"`, per tool. `{"claude": "opus"}` by default |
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
- agy is started with `--no-server` where agy has that flag, so that its hooks belong to the session. Its conversations then do not stay alive in the shared server after the session ends. `agy agentview` is run without supervision and without the flag. This is not yet confirmed with the real agy.
- Usage is read through each tool's own usage command, which does not call a model. That happens when you use a session and the last lookup is over 5 minutes old, or every 5 minutes with the menu bar (5 to 10 with the tray). The prompt that starts a lookup is still judged by the previous numbers, and numbers over an hour old are ignored, so the first prompt after a long break may not warn or hop.

## Status

Version 0.1. The automated tests cover hopping, cancelling and returning with stand-in tools. They include runs that start in Claude Code, Codex and agy. For Codex and agy the stand-ins follow what limithop expects from those tools, so they do not show that the real tools behave that way. Hops from Claude Code to another model and to Codex were also tried with the real tools, using made-up usage numbers. Asking in the chat was tried with the real tools in two ways: Claude Code to another model, and Codex to Claude Code. Asking inside agy was not. Codex to agy was tried up to agy's folder trust prompt. A hop at a limit that was really reached, and the tray on a Windows desktop, still need reports. [Tell us how it went](https://github.com/synkle/limithop/issues).

To convert or hand over a session yourself, look at [baton](https://github.com/kaseban/baton), [Continuo](https://github.com/yoavf/continuo) and [handoff](https://github.com/TStansel/handoff).

## Contributing

```sh
python3 -m unittest discover -s tests
```

No packages or accounts needed. Tool differences live in `tools.py`, the choice of the next stop in `core.py` (`auto_next`), the session swap in `run.py` and the MCP tools in `mcp.py`. Good first contributions: another agent in `tools.py`, a language next to `ko.py`, or [native Windows hopping](https://github.com/synkle/limithop/blob/main/docs/windows.md#porting-hopping-to-native-windows).

MIT licensed. Not affiliated with Anthropic, OpenAI or Google.
