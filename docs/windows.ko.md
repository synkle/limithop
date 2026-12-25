[English](windows.md) | 한국어

# 윈도우에서 쓰기

| 기능 | WSL | 일반 윈도우(PowerShell) |
|---|---|---|
| 자동 전환, 인계 메모, `next` | 리눅스와 같은 방식 | 지원하지 않음 |
| 사용량 표시·설정 트레이 | 됨 | 됨 |

트레이 코드는 PowerShell 7 에서 메뉴 구성과 명령 호출을 시험했습니다. 실제 윈도우 화면과 WSL 에서는 아직 확인하지 못했으니, 문제가 보이면 이슈로 알려 주세요.

## 1. WSL 에서 자동 전환 쓰기 (권장)

관리자 PowerShell 에서 WSL 을 설치하고 다시 시작합니다.

    wsl --install

이후는 모두 WSL 터미널 안에서 합니다. Claude Code, Codex, agy 도 WSL 안에 설치하고 로그인해야 합니다. 윈도우 쪽에 설치한 것과는 로그인과 대화 기록이 따로입니다.

    sudo apt install -y git python3 procps
    git clone https://github.com/synkle/limithop ~/limithop
    ~/limithop/install.sh
    echo 'eval "$($HOME/.local/bin/limithop shell-init)"' >> ~/.bashrc

새 터미널을 열고 `limithop doctor` 로 확인합니다.

## 2. 트레이 아이콘

저장소를 윈도우 폴더에도 받고, 일반 PowerShell 에서 실행합니다.

    git clone https://github.com/synkle/limithop $HOME\limithop
    powershell -ExecutionPolicy RemoteSigned -File $HOME\limithop\windows\install-tray.ps1

- 로그인할 때마다 자동으로 뜹니다. 끄려면 같은 명령 뒤에 `-Remove` 를 붙입니다.
- 아이콘의 숫자는 가장 최근에 쓴 계정의 사용률입니다. 오른쪽 버튼을 누르면 모든 계정과 설정이 나옵니다.
- WSL 에 limithop 가 있으면 그 설정과 사용량을 보여 줍니다. 없으면 윈도우에 설치한 도구를 조회하며, 이때는 파이썬 3.9 이상과 아래 명령으로 만든 설정이 필요합니다.

      py -I -X utf8 -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from limithop.cli import main; sys.exit(main())" "$HOME\limithop\src" init

- 어느 쪽을 볼지 정하려면 `install-tray.ps1 -Mode wsl` 또는 `-Mode native` 를 씁니다.
- 업데이트는 윈도우 폴더에서 `git pull` 을 하고, 트레이 메뉴에서 **끝내기**를 누른 뒤 `install-tray.ps1` 을 다시 실행합니다. WSL 안의 limithop 는 따로 받은 저장소이니 그쪽에서도 업데이트합니다.

## 3. WSL 없이 손으로 이어가기

자동 전환이 없어도 아래처럼 이어갈 수 있습니다.

| 하려는 일 | 방법 |
|---|---|
| 같은 대화를 다른 모델로 | 세션 안에서 `/model`, 또는 `claude --resume <세션 ID> --model opus` |
| Codex 로 | 막히기 전에 "지금까지 한 일, 남은 일, 바뀐 파일을 `HANDOFF.md` 에 적어 줘" 라고 시킨 뒤, 같은 폴더에서 `codex "HANDOFF.md 를 읽고 이어서 해 줘"` |
| agy 로 | 위와 같이 메모를 남기고 `agy -i "HANDOFF.md 를 읽고 이어서 해 줘"` |

이미 막혔다면 새 도구에 `git status` 와 `git diff` 를 먼저 보게 하세요.

## 4. 자동 전환을 윈도우로 옮기려는 분께

도구별 규칙(`tools.py`), 넘어갈 곳 결정(`core.py`), 훅 판단(`hook.py` 의 `handle`)은 그대로 쓸 수 있습니다. 바꿔야 할 곳은 네 군데입니다.

| 위치 | 지금 쓰는 것 | 윈도우에서 필요한 것 |
|---|---|---|
| `run.py` 의 실행·감시 | `posix_spawn`, `waitpid` | `CreateProcess` 와 종료 대기. 같은 콘솔을 물려줘야 합니다. |
| `run.py` 의 `_terminate` | SIGTERM 으로 종료 훅까지 마치게 함 | SIGTERM 이 없습니다. 강제 종료는 종료 훅을 건너뛰므로 `CTRL_BREAK_EVENT` 등으로 정상 종료되는지 도구마다 확인해야 합니다. |
| `run.py` 의 `_countdown`·화면 복구 | `termios` | `msvcrt` 키 입력, `SetConsoleMode` 저장·복구 |
| `hook.py` 의 `_processes` | `ps` | 프로세스 부모 관계 조회(Toolhelp 또는 CIM) |

이 밖에 `bin/limithop` 를 대신할 실행 파일, 훅 명령 경로, PowerShell 용 `shell-init`, 심볼릭 링크 권한이 없는 환경의 `Claude.share` 처리가 필요합니다.

꼭 지켜야 할 조건은 시험에 있습니다(`tests/test_relay.py` 의 `EndToEnd`). 보내려던 요청을 잃지 않을 것, 실패하면 원래 세션으로 돌아갈 것, 취소가 들을 것, 세션 안에서 다시 띄운 도구가 바깥 세션을 바꾸지 못할 것입니다.
