# Set up limithop (instructions for AI agents)

You are reading this because a user asked you to install limithop on their computer. limithop watches the usage limits of Claude Code, Codex and Antigravity CLI (`agy`) and moves the next prompt to another model or tool before a limit is reached.

Work through the steps in order. Talk to the user in their language. Stop and show the error if a step fails.

## Rules

- Ask before you turn on a hop to another tool. It sends the user's work to another company (Codex: OpenAI, agy: Google, Claude: Anthropic).
- Ask before you edit `~/.zshrc` or `~/.bashrc`, and before you add the MCP server.
- Never read, copy or print login files or tokens. limithop uses the logins that already exist.
- Do not trust the Codex hooks for the user. They do that themselves in step 7.
- Do not set up automatic switching between accounts of the same service. limithop refuses it on purpose.

## 1. Check the computer

```sh
uname -s; python3 --version; command -v uv claude codex agy
```

You need macOS or Linux, Python 3.9 or later, and at least one of `claude`, `codex` and `agy`. On Windows only the usage tray works natively: follow [windows.md](windows.md) instead, or do these steps inside WSL.

## 2. Install

With uv:

```sh
uv tool install git+https://github.com/synkle/limithop
limithop init --yes
```

Without uv:

```sh
git clone https://github.com/synkle/limithop ~/limithop
~/limithop/install.sh --yes
```

This writes `~/.config/limithop/config.json` and adds hooks to the tools that are installed. Existing hooks stay, and the original files are copied to `~/.local/state/limithop/backup`. If `limithop` is not found, use `~/.local/bin/limithop` and tell the user to add `~/.local/bin` to their PATH.

## 3. Ask where hops may go

Right now limithop only switches to another model on the same account. Ask the user:

1. Which folders hold their projects, and do they want to keep groups apart, such as work and personal?
2. For each group, may limithop hand work over to Codex or agy? Name the company that would receive it.

If they want this, add one entry per group to `contexts` in `~/.config/limithop/config.json` and leave the rest of the file as it is:

```json
"contexts": {
  "work": {"label": "Work", "paths": ["~/work"], "accounts": ["claude"], "auto": ["model"]},
  "personal": {"label": "Personal", "paths": ["~/code"], "accounts": ["claude", "codex"], "auto": ["model", "codex"]}
}
```

- `accounts` and `auto` use the names under `accounts` in the same file. `"model"` means another model on the same account.
- `auto` is the order to try. List at most one account per tool.

Check it with `limithop config show`, which reports mistakes.

## 4. More than one account (only if the user has them)

Ask whether the user has more than one account of a tool, for example a work and a personal Claude account. If so, add one entry per account under `accounts`. The name becomes a command:

```json
"accounts": {
  "claude": {"tool": "claude"},
  "claude-work": {"tool": "claude", "dir": "~/.claude-work", "email": "name@company.example"},
  "codex": {"tool": "codex"}
}
```

- `dir` is a separate profile folder, so each account keeps its own login. For Claude it shares instructions, settings and chat history with `~/.claude`; add `"share": false` to keep them apart.
- `email` (Claude only) makes limithop check the login. The first time the user runs the new command, a browser opens and they log in themselves.
- Put each account into the `accounts` list of the context it belongs to, so that `limithop status` and `limithop next` show the right ones per folder.
- limithop never hops between accounts of the same service on its own, and `auto` may list one account per tool. The user picks another account with `limithop next`. Do not work around this.

Then run `limithop init --yes` again, which adds the hooks for the new profiles.

## 5. Add the shell commands

With the user's permission, add this line once to `~/.zshrc` (zsh) or `~/.bashrc` (bash):

```sh
eval "$(PYTHONPATH= limithop shell-init)"
```

Hopping only works in sessions started after this, from a new terminal, with the account names as commands (`claude`, `codex`, `agy`, `claude-work` …).

## 6. Ask about the MCP server

Ask the user whether they want to connect the limithop MCP server. Tell them:

- what it adds: in a new session they can ask "how much of my limits is left?" or say "hand this to Codex", and the agent can find and pick up their earlier sessions in a folder;
- what it changes: one entry named `limithop` in the MCP settings of each installed tool (Claude Code, Codex, agy), once per profile;
- what it cannot do: change settings, or hop to a stop they did not allow in step 3.

Only if they say yes:

```sh
limithop mcp install
```

If they say no, skip this step. Everything else works without it, and they can run the command later.

## 7. Check and report

```sh
limithop doctor
limithop status
```

Tell the user:

- what you installed, which files changed, and which stops are allowed in which folders;
- to open a **new terminal**, because the session you are in now cannot hop;
- if they use Codex: to open `codex`, review the limithop hooks in `/hooks` and trust them. Codex does not run them before that;
- that they get a warning at 80%, a hop with a 10 second countdown at 90%, and that `n` cancels it;
- whether the MCP server was added, and that `limithop mcp remove` takes it out again;
- that `limithop uninstall` removes the hooks and the MCP server.

## Later requests

| The user wants | Do |
|---|---|
| Other thresholds | `limithop config set warn 70`, `limithop config set switch 85` |
| Warnings only | `limithop config set auto_switch off` |
| To allow or forbid a stop | `limithop config set auto.<context>.<account> on` or `off` (ask first for `on`) |
| To continue an old session | They run `limithop next` in that folder: it asks questions, so you cannot run it for them |
| To update | `git -C ~/limithop pull`, or `uv tool upgrade limithop` (`pipx upgrade limithop`) followed by `limithop init --yes`, `limithop mcp install` if they use the MCP server, and, with their permission, the shell line of step 5 if theirs is older. Codex users trust the hooks in `/hooks` again. Then a new terminal, and restart open sessions |
| To remove it | `limithop uninstall`, then delete the `shell-init` line |

More detail: [README](../README.md).
