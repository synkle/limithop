<p align="center"><img src="docs/logo.svg" width="96" alt="limithop logo"></p>

# limithop

**코딩 에이전트 사용량이 91%일 때, 막히기 전에 다음 요청을 다른 모델이나 Codex, Antigravity 로 옮겨 줍니다.**

기본 설정에서는 같은 Claude 계정의 대체 모델로만 바꿉니다. Opus 가 아닌 모델의 한도만 거의 찼을 때 도움이 됩니다. 계정 전체 한도가 거의 찼을 때는 Codex 나 agy 같은 다른 도구로 넘기는 것을 허용해 둬야 넘어갑니다.

[English](README.md) | 한국어

![Claude Code 에 친 요청이 Codex 로 넘어가 이어지는 실제 녹화](docs/demo.svg)

<sub>실제 화면이고 기다리는 시간만 줄였습니다. 이 계정이 84%여서 전환 기준을 80%로 낮추고 찍었습니다.</sub>

Claude Code, Codex, Antigravity CLI(`agy`)의 한도를 지켜보다가, 여유가 있을 때 하던 일을 이어서 넘깁니다. 맥과 리눅스에서 돌고 python 3.9 이상이면 됩니다. 윈도우는 [윈도우 안내](docs/windows.ko.md)를 보세요.

## 무엇을 하나

| 시점 | 동작 |
|---|---|
| 80% (`warn`) | 한 번 경고합니다. |
| 90% (`switch`) | 새 요청을 보내면 그 요청을 들고, 허용한 곳 가운데 여유 있는 모델이나 도구로 넘어갑니다. 갈 곳이 없으면 메모만 저장하고 그대로 둡니다. 진행 중인 답변은 끊지 않습니다. |
| 한도 도달 | 인계 메모를 저장하고, 허용한 곳 가운데 여유 있는 곳에서 중단된 일을 이어서 시킵니다. |

넘어가기 전에 10초를 셉니다. Enter 는 바로 전환, `n` 은 취소입니다. 취소하면 원래 세션으로 돌아가고, 그 실행에서는 다시 묻지 않습니다.
넘어갈 도구가 없거나 로그인이 풀렸으면 세션을 끝내지 않고, 넘어간 도구가 바로 오류로 끝나면 보내려던 요청과 함께 원래 세션으로 돌아옵니다.

같은 계정의 다른 모델로 바꿀 때는 대화를 그대로 이어받습니다. 다른 도구로 넘어갈 때는 최근 요청, 마지막 답변, git 상태를 담은 메모를 읽고 시작합니다.

## 설치

**AI 에게 맡기기.** Claude Code, Codex, agy 에 아래 문장을 그대로 붙여 넣으세요.

```text
https://raw.githubusercontent.com/synkle/limithop/main/docs/agents.md 를 읽고, 그 안내대로 이 컴퓨터에 limithop 을 설치해줘.
```

다른 회사 도구로 넘기는 설정과 MCP 서버 연결은 하기 전에 먼저 물어봅니다. 직접 설치하려면 다음과 같이 합니다.

    uv tool install git+https://github.com/synkle/limithop
    limithop init

uv 가 없으면 저장소를 받아 설치합니다.

    git clone https://github.com/synkle/limithop ~/limithop
    ~/limithop/install.sh

설치가 묻는 것: 작업 용도(회사·개인 등), 폴더, 다른 도구로 자동으로 넘길지. 끝나면 셸 설정에 한 줄을 넣습니다.

    eval "$(PYTHONPATH= limithop shell-init)"     # ~/.zshrc 또는 ~/.bashrc

그러면 설정에 적은 계정 이름이 그대로 명령이 됩니다(`claude`, `codex`, `cc` …). 자동 전환은 이 명령으로 연 세션에서만 동작합니다.
원래 프로그램을 그냥 쓰려면 `command claude` 처럼 부릅니다.

**Codex 를 쓴다면** 새 훅을 승인해야 합니다. `codex` 를 열면 나오는 확인 창이나 `/hooks` 에서 limithop 훅을 확인하고 신뢰로 표시하세요. 승인하기 전에는 Codex 로 넘어갈 때마다 확인 창이 먼저 뜨고, Codex 에서 시작하는 전환은 동작하지 않습니다.

업데이트는 `uv tool upgrade limithop`, `pipx upgrade limithop`, 또는 받은 저장소에서 `git pull` 로 하고, 새 터미널을 열고 열려 있던 세션을 다시 엽니다. **uv, pipx, pip 로 설치한 0.1.1 이하에서 올린다면** `limithop init` 을 다시 실행하고, MCP 서버를 쓰면 `limithop mcp install` 도 다시 실행하고, 셸 설정의 limithop 줄을 위 문구로 바꿉니다. Codex 를 쓰면 `/hooks` 에서 훅을 다시 신뢰로 표시합니다.

확인은 `limithop doctor`, 되돌리기는 `limithop uninstall` 입니다. 훅을 넣을 때 원본은 `~/.local/state/limithop/backup` 에 남깁니다.

## 대화로 시키기 (MCP)

    limithop mcp install

Claude Code, Codex, agy 에 로컬 MCP 서버를 등록합니다. 새로 연 세션부터 이렇게 말하면 됩니다.

| 이렇게 말하면 | 쓰는 도구 |
|---|---|
| "한도 얼마나 남았어?" | `usage` |
| "이거 코덱스로 넘겨서 테스트 마무리해줘" | `hop` |
| "여기서 클로드로 뭐 하고 있었지?" | `sessions` |
| "그 세션 이어서 하자" | `handoff` |

전환은 지금 답변이 끝난 뒤 시작하고, 똑같이 카운트다운 중에 취소할 수 있습니다. AI 는 직접 허용한 곳으로만 넘길 수 있고 설정은 바꾸지 못합니다. `hop` 은 limithop 으로 연 세션에서만 되고, 나머지 셋은 어디서나 됩니다. 도구에 따라 처음 부를 때 허용할지 묻습니다.

다른 MCP 클라이언트에는 명령 `limithop`, 인자 `mcp` 로 등록합니다. 해제는 `limithop mcp remove` 입니다.

## 명령

| 명령 | 하는 일 |
|---|---|
| `limithop status` | 계정별 사용률 (`--json` 가능) |
| `limithop next` | 이 폴더의 세션을 골라 다른 모델·도구·계정으로 이어가기 |
| `limithop run <계정> [-- 인자]` | 계정으로 도구 실행. 셸 명령이 부르는 것과 같습니다. |
| `limithop open <계정> [--cwd <폴더>] [--with <앱>]` | 터미널 앱에 새 세션 열기 |
| `limithop mcp install` / `mcp remove` | MCP 서버 등록·해제 |
| `limithop doctor` | 설치·로그인·훅 점검 |
| `limithop config show` / `config set <항목> <값>` | 설정 보기·바꾸기 |

## 상단바·트레이

모든 계정의 사용률을 늘 보여 주고, 메뉴에서 자동 전환, 경고·전환 기준, 용도별로 넘어갈 곳을 바꿀 수 있습니다.

- **맥:** [SwiftBar](https://github.com/swiftbar/SwiftBar) 를 설치하고 플러그인 폴더에 `limithop.5m.sh` 를 만들어 실행 권한을 줍니다.

      #!/bin/sh
      exec "$HOME/.local/bin/limithop" menubar

- **윈도우:** `windows/install-tray.ps1`. 자세한 내용은 [윈도우 안내](docs/windows.ko.md)에 있습니다.

맥에서는 계정마다 **새 세션 열기**에 최근 폴더가 나오고, 누르면 그 폴더에서 그 계정의 세션이 iTerm2·Herdr·Terminal 에 열립니다. 앱은 **여는 앱**에서 고릅니다. 다른 터미널은 `launchers` 에 `{cmd}`·`{cwd}`·`{account}` 를 넣은 명령으로 추가합니다. 예: `"wezterm": "wezterm start -- /bin/zsh -lic {cmd}"` (자리표시자는 따옴표로 감싸지 않습니다).

## 설정 `~/.config/limithop/config.json`

예시는 `config.example.json` 에 있습니다. 자주 바꾸는 값은 명령으로도 바꿉니다.

    limithop config set auto_switch off
    limithop config set switch 85
    limithop config set auto.company.codex on

- `accounts`: 이름이 곧 명령입니다. `tool`(claude·codex·agy), `dir`(설정 폴더를 따로 쓸 때), `email`(클로드, 다르면 로그인 안내), `args`(늘 붙일 인자).
- 클로드 계정에 `dir` 을 주면 지침·설정·대화 기록은 `~/.claude` 와 공유하고 로그인만 나눕니다. `~/.claude.json` 의 MCP 서버 설정은 그 안에 든 키까지 새 프로필로 복사합니다. 싫으면 `"share": false`.
- `contexts`: 폴더별 용도. `accounts` 는 그 용도에 쓰는 계정, `auto` 는 자동으로 넘어갈 순서입니다. `"model"` 은 같은 계정의 대체 모델입니다. 저절로 모델을 바꾸는 것은 기본 설정에서는 Claude Code 에서만 되고(`opus`, 설정은 `fallback_model`), 세션이 이미 그 모델이 아니고 계정 전체 한도와 그 모델의 한도에 모두 여유가 있을 때만 됩니다.
- 어느 용도에도 없는 폴더에서는 다른 도구로 자동으로 넘기지 않습니다.
- `menubar`: 맥 상단바에 보일 것. `numbers`(기본), `logo`, `both`.
- `launcher`: 새 세션을 여는 앱. `iterm`·`herdr`·`terminal` 또는 `launchers` 의 이름. 비우면 설치된 것 중 이 순서로 고릅니다.
- `launchers`: 직접 정의한 앱. `{"이름": "{cmd} 를 넣은 명령"}`.
- `lang`: `ko` 또는 `en`.
- `auto_switch: false` 면 경고와 메모만 남깁니다.

## 알아둘 점

- **다른 도구로 넘기면 작업 내용이 그 회사로 전송됩니다.** 그래서 `auto` 의 기본값은 `["model"]` 이고, 다른 도구는 용도마다 직접 켭니다. 회사 코드는 회사 정책을 먼저 확인하세요.
- **같은 서비스의 계정은 자동으로 바꾸지 않습니다.** 한도를 피하려고 계정을 자동으로 돌리면 이용약관의 제한 우회에 해당할 수 있어서, 설정으로도 켤 수 없게 했습니다. 다른 계정은 `limithop next` 에서 직접 고릅니다.
- 각 도구의 로그인 비밀번호와 토큰은 복사하지 않습니다. 클로드 계정에 `email` 을 설정하면 로그인된 이메일 주소를 읽어 확인합니다. 컴퓨터마다 각 도구로 직접 로그인합니다.
- 인계 메모에서 비밀번호·토큰·키처럼 보이는 값은 가리지만, 알아볼 수 있는 모양만 가립니다. 명령 인자로 준 비밀번호(`-pSECRET`), "SECRET 이 비밀번호야" 같은 문장, 따옴표 없이 띄어 쓴 비밀번호, 목록의 둘째 값부터, 코드 속 기본값, 모르는 형식의 토큰은 놓칩니다. 메모에는 가리지 않은 전체 대화 기록의 위치도 적혀 있어 다음 도구가 열어 볼 수 있습니다. 메모는 본인만 읽을 수 있는 권한으로 저장합니다.
- 보내려던 요청은 친 그대로 다음 도구에 전달합니다.
- Codex 와 agy 는 처음 여는 폴더에서 신뢰 확인 창을 먼저 띄울 수 있습니다. 확인해야 작업이 이어집니다.
- `/`, `!`, `<` 로 시작하는 요청과 100 KB 가 넘는 요청은 옮기지 않습니다. Claude Code 에서는 그림을 첨부한 요청도 옮기지 않습니다(첨부를 훅에 알려 주는 버전일 때). Codex 와 agy 에서는 그림을 알아채지 못해 글만 넘어갈 수 있으니, 카운트다운에서 `n` 으로 취소하세요. 그러면 글만 원래 세션에 바로 다시 전송되니, 그림은 다음 요청에 첨부하세요. 어느 도구에서든 그림이 있는 요청을 처리하던 중 한도에 걸리면, 메모의 글만으로 다른 곳에서 이어질 수 있습니다.
- Claude Code 가 계획 모드이거나, 모든 권한 확인을 건너뛰는 인자(`--dangerously-skip-permissions` 등)로 연 Claude Code·Codex 세션에서 권한을 조였으면 자동으로 넘기지 않습니다. 다시 띄우면 그 제한이 풀리기 때문입니다. Codex 의 계획 모드, 그런 인자 없이 연 세션에서 조인 권한, agy 의 상태는 알 수 없어 넘어갈 수 있습니다. 전환을 취소해도 세션을 다시 띄우므로 제한이 남아 있는지 확인하세요. 그 제한이 꼭 필요하면 `limithop config set auto_switch off` 로 자동 전환을 끄세요.
- 실행할 때 준 권한·폴더 인자는 같은 도구로 이어갈 때 유지되고, 다른 도구로는 옮겨지지 않습니다. 모르는 인자가 있으면 그 실행의 자동 전환을 끕니다.
- 세션이 다른 용도의 폴더로 옮겨 갔으면, 시작한 폴더와 지금 폴더가 모두 허용한 곳으로만 넘어갑니다.
- Codex 는 공용 백그라운드 서버 없이(`--no-daemon`) 띄웁니다. 그래야 훅이 이 실행과 연결됩니다.
- 전환하면 원래 세션이 끝나므로, 그 세션이 뒤에서 돌리던 작업도 함께 끝납니다.
- 사용률은 각 도구의 조회 기능으로 5분마다 확인합니다. 모델을 부르지 않아 토큰을 쓰지 않습니다.

## 현재 상태

0.1 판입니다. 전환·취소·복귀는 대역 프로그램으로 자동 시험합니다. 클로드에서 다른 모델과 Codex 로 넘어가는 것은 사용량 숫자만 꾸며 실제 도구로 확인했고, Codex 에서 agy 로는 agy 의 폴더 신뢰 창까지 확인했습니다. 대화로 시키는 것은 실제 도구로 두 가지를 확인했습니다. Claude Code 에서 다른 모델로, Codex 에서 Claude Code 로입니다. agy 안에서 시키는 것은 아직입니다. 실제로 한도에 걸린 상황과 윈도우 화면의 트레이는 아직 확인하지 못했습니다. [이슈](https://github.com/synkle/limithop/issues)로 알려 주세요.

## 개발

    python3 -m unittest discover -s tests

도구별 차이는 `tools.py`, 넘어갈 곳을 정하는 규칙은 `core.py` 의 `auto_next`, 세션 교체는 `run.py`, MCP 도구는 `mcp.py` 에 있습니다.
