English | [한국어](windows.ko.md)

# limithop on Windows

| | WSL | Native Windows (PowerShell) |
|---|---|---|
| Automatic hopping, handoff memo, `next` | Same code as on Linux | Not supported |
| Usage and settings in the tray | Yes | Yes |

The tray's menu and command building were tested in PowerShell. It has not been tried on a Windows desktop or with WSL yet, so please open an issue if something looks wrong.

## 1. Hopping in WSL (recommended)

Install WSL from an administrator PowerShell and restart:

    wsl --install

Do the rest inside the WSL terminal. Install and log in to Claude Code, Codex or agy there too: logins and chat history are separate from the Windows side.

    sudo apt install -y git python3 procps
    git clone https://github.com/synkle/limithop ~/limithop
    ~/limithop/install.sh
    echo 'eval "$($HOME/.local/bin/limithop shell-init)"' >> ~/.bashrc

Open a new terminal and run `limithop doctor`.

## 2. Tray icon

Clone the repository to a Windows folder as well and run this in a normal PowerShell:

    git clone https://github.com/synkle/limithop $HOME\limithop
    powershell -ExecutionPolicy RemoteSigned -File $HOME\limithop\windows\install-tray.ps1

- It starts at every login. Add `-Remove` to the same command to stop that.
- The number is the usage of the account you used last. Right-click for all accounts and settings.
- If limithop is installed in WSL, the tray shows that one. Otherwise it reads the tools installed on Windows, which needs Python 3.9 or later and a config:

      py -I -X utf8 -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from limithop.cli import main; sys.exit(main())" "$HOME\limithop\src" init

- `install-tray.ps1 -Mode wsl` or `-Mode native` picks one explicitly.
- To update, run `git pull` in the Windows folder, choose Quit in the tray menu and run `install-tray.ps1` again. limithop inside WSL is a checkout of its own: update it there as well.

## 3. Continuing by hand without WSL

| To continue with | Do this |
|---|---|
| Another model, same chat | `/model` in the session, or `claude --resume <session id> --model opus` |
| Codex | Before you are blocked, ask: "Write what was done, what is left and which files changed to `HANDOFF.md`". Then, in the same folder: `codex "Read HANDOFF.md and continue"` |
| agy | The same memo, then `agy -i "Read HANDOFF.md and continue"` |

Already blocked? Ask the new tool to look at `git status` and `git diff` first.

## Porting hopping to native Windows

The tool rules (`tools.py`), the choice of the next stop (`core.py`) and the hook decisions (`handle` in `hook.py`) can stay. Four places need a Windows version:

| Where | Now | Needed on Windows |
|---|---|---|
| Launch and wait in `run.py` | `posix_spawn`, `waitpid` | `CreateProcess` and waiting, sharing the same console |
| `_terminate` in `run.py` | SIGTERM, so exit hooks still run | No SIGTERM. Killing skips exit hooks, so check per tool whether `CTRL_BREAK_EVENT` or similar ends it cleanly |
| `_countdown` and screen reset in `run.py` | `termios` | `msvcrt` keys, saving and restoring `SetConsoleMode` |
| `_processes` in `hook.py` | `ps` | Parent processes through Toolhelp or CIM |

You also need an executable in place of `bin/limithop`, its path in the hook commands, a PowerShell `shell-init`, and a way for `Claude.share` to work without symlink rights.

The rules that must hold are in `EndToEnd` in `tests/test_relay.py`: never lose the pending prompt, return to the original session on failure, obey cancel, and never let a tool started inside a session replace the outer one.
