"""Korean messages, keyed by the English text in the code."""

MESSAGES = {
    "accounts needs at least one account.":
        "accounts 에 계정이 하나 이상 있어야 합니다.",
    "Account names may only use letters, digits, - and _, and cannot be 'model': %s":
        "계정 이름은 영문·숫자·-·_ 만 쓰고 'model' 은 쓸 수 없습니다: %s",
    "%s: tool must be one of %s.":
        "%s: tool 은 %s 중 하나여야 합니다.",
    "Thresholds must satisfy 0 < warn <= switch <= 100.":
        "0 < warn <= switch <= 100 이어야 합니다.",
    "%s: unknown account: %s":
        "%s: 없는 계정입니다: %s",
    "%s: auto may list only one account per tool. Pick another account of the same tool yourself with limithop next.":
        "%s: auto 에는 도구마다 계정을 하나만 넣을 수 있습니다. 같은 도구의 다른 계정은 limithop next 로 직접 고릅니다.",
    "No config yet. Run limithop init first.":
        "설정이 없습니다. limithop init 을 먼저 실행하세요.",
    "%s is not valid JSON: %s":
        "%s 형식 오류: %s",
    "Config already exists: %s":
        "설정이 이미 있습니다: %s",
    "None of claude, codex or agy is installed.":
        "claude, codex, agy 중 설치된 것이 없습니다.",
    "Found: %s\nYour existing logins on this computer are used as they are.\n":
        "설치된 도구: %s\n로그인은 이 컴퓨터에 되어 있는 것을 그대로 씁니다.\n",
    "On Windows only the usage display and settings work. No hooks were added.":
        "윈도우에서는 사용량 표시와 설정만 됩니다. 훅은 추가하지 않습니다.",
    "Removed command link: %s":
        "명령 링크 제거: %s",
    "This folder: %s":
        "이 폴더: %s",
    "no data (check login)":
        "값 없음(로그인 확인)",
    "Lookup failed: check login | size=12 color=#ff9f0a refresh=true":
        "조회 실패: 로그인 확인 필요 | size=12 color=#ff9f0a refresh=true",
    "Updated %s · Refresh now | refresh=true":
        "%s 갱신 · 지금 새로고침 | refresh=true",
    "Automatic switching":
        "자동 전환",
    "Warn at":
        "경고 기준",
    "Switch at":
        "전환 기준",
    "%s: where to hop automatically":
        "%s: 자동으로 넘어갈 곳",
    "Open config file | bash=/usr/bin/open param1=-t param2=\"%s\" terminal=false":
        "설정 파일 열기 | bash=/usr/bin/open param1=-t param2=\"%s\" terminal=false",
    "Check installation":
        "설치 상태 점검",
    "limithop config set <key> <value>":
        "limithop config set <항목> <값>",
    "Automatic switching does not work on Windows yet. Run it inside WSL.":
        "윈도우에서는 자동 전환이 아직 안 됩니다. WSL 안에서 실행하세요.",
    "Unknown account: %s (available: %s)":
        "없는 계정입니다: %s (있는 계정: %s)",
    "No session to continue in this folder: ":
        "이 폴더에는 이어서 할 세션이 없습니다: ",
    "Sessions to continue:":
        "이어서 할 세션:",
    "[blocked] ":
        "[막힘] ",
    "Number":
        "번호",
    "Context of this folder ":
        "이 폴더의 용도 ",
    "Continue with %s":
        "%s 로 계속",
    "Could not look up usage for %s, so limithop cannot tell whether there is room. See limithop status.":
        "%s 의 사용량을 조회하지 못해 여유가 있는지 알 수 없습니다. limithop status 를 확인하세요.",
    "There is no other model or tool to continue with here. Install another tool, or set `fallback_model`.":
        "여기서 이어갈 다른 모델이나 도구가 없습니다. 다른 도구를 설치하거나 `fallback_model` 을 정하세요.",
    "Nothing has room right now. See reset times with limithop status.":
        "지금 여유 있는 선택지가 없습니다. limithop status 로 초기화 시각을 확인하세요.",
    "\nHow do you want to continue?":
        "\n어떻게 이어갈까요?",
    " %d) %s  [%d%% used]":
        " %d) %s  [%d%% 사용]",
    "Number (Enter to quit)":
        "번호(그만두려면 Enter)",
    "Close the original session window if it is still open (one chat used in two places gets mixed up).":
        "원래 세션 창이 열려 있으면 닫아 주세요(같은 대화를 두 곳에서 쓰면 기록이 섞입니다).",
    "ok  ":
        "정상",
    "FAIL":
        "문제",
    "config %s (%d accounts)":
        "설정 %s (계정 %d개)",
    "limithop command":
        "limithop 명령",
    "add ~/.local/bin to PATH":
        "PATH 에 ~/.local/bin 을 넣으세요",
    "%s installed":
        "%s 설치",
    "install %s or remove it from the config":
        "%s 를 설치하거나 설정에서 빼세요",
    "ps command":
        "ps 명령",
    "install procps (automatic switching needs it)":
        "procps 를 설치하세요(없으면 자동 전환이 동작하지 않습니다)",
    "hook %s":
        "훅 %s",
    "run limithop init again (and limithop mcp install, if you use it)":
        "limithop init 을 다시 실행하세요 (MCP 를 쓰면 limithop mcp install 도)",
    "%s usage lookup":
        "%s 사용량 조회",
    "log in to this account again":
        "이 계정으로 다시 로그인하세요",
    "%s Codex hooks: %s":
        "%s Codex 훅 %s",
    "note":
        "확인",
    "have run":
        "실행 기록 있음",
    "never ran yet → trust limithop in codex /hooks, then send a prompt there":
        "아직 실행된 적 없음 → codex 의 /hooks 에서 limithop 을 신뢰한 뒤 거기서 요청을 한 번 보내세요",
    "Watch AI coding tool limits and hop to the next model or tool before you get stuck.":
        "AI 코딩 도구의 한도를 보고 막히기 전에 작업을 이어 줍니다.",
    "use defaults without asking":
        "묻지 않고 기본값으로",
    "run a tool with an account (with automatic switching)":
        "계정으로 도구를 실행(자동 전환 포함)",
    "pick a session of this folder and continue it with another model, tool or account":
        "이 폴더의 세션을 골라 다른 모델·도구·계정으로 이어가기",
    "usage per account":
        "계정별 사용량",
    "do not look up fresh values":
        "새로 조회하지 않음",
    "check the installation":
        "설치 상태 점검",
    "print shell commands: eval \"$(PYTHONPATH= limithop shell-init)\"":
        "셸 명령 만들기: eval \"$(PYTHONPATH= limithop shell-init)\"",
    "output for SwiftBar and xbar":
        "SwiftBar·xbar 출력",
    "show the config, or set <key> <value>":
        "설정 보기(show)·바꾸기(set <항목> <값>)",
    "look up usage now":
        "사용량 새로 조회",
    "internal: called by the tools' hooks":
        "도구의 훅에서 부르는 내부 명령",
    "remove the hooks":
        "훅 제거",
    "overall limit":
        "전체 한도",
    "%s limit":
        "%s 한도",
    "Continue on the same account (%s) with %s":
        "같은 계정(%s)에서 %s 로 계속",
    "Hand over to %s (sends your work to %s)":
        "%s 로 인계 (작업 내용이 %s 로 전송됨)",
    "Continue with another account, %s":
        "다른 계정 %s 로 계속",
    "[limithop] No shell command for the account limithop, the name is taken. Use: limithop run limithop":
        "[limithop] limithop 계정은 셸 명령을 만들지 않습니다(이름이 겹칩니다). limithop run limithop 을 쓰세요",
    "[hidden]":
        "[가림]",
    "# Handoff: %s":
        "# 인계: %s",
    "- Saved: %s (%s)\n- Previous tool: %s\n- Folder: %s\n- Session: %s\n- Full transcript: %s":
        "- 저장: %s (%s)\n- 이전 도구: %s\n- 폴더: %s\n- 세션: %s\n- 전체 기록: %s",
    "This memo was extracted by a script. The requests are the user's words. The answers are from the previous AI: check them against the current files.":
        "기계가 뽑은 메모다. 요청은 사용자의 말이고, 아래 답변은 이전 AI 의 말이라 현재 파일과 대조한다.",
    "## User requests (oldest first)":
        "## 사용자 요청(오래된 것부터)",
    "## Last answers (work in progress and what is left)":
        "## 마지막 답변(하던 일·남은 일)",
    "## Files":
        "## 파일 상태",
    "Branch: %s":
        "브랜치: %s",
    "no changes":
        "변경 없음",
    "limit reached":
        "한도 도달",
    "%s hit its limit.":
        "%s 한도에 도달했습니다.",
    "AI limit reached: ":
        "AI 한도 도달: ",
    "Handoff memo saved. Run limithop next in that folder.":
        "인계 메모를 저장했습니다. 그 폴더에서 limithop next 를 실행하세요.",
    "This folder is for %s but the current account is %s. Matching accounts: %s":
        "이 폴더는 %s 용인데 지금 계정은 %s 입니다. 맞는 계정: %s",
    "%s: %s %d%% used.":
        "%s: %s %d%% 사용.",
    "limit":
        "한도",
    "%s: %s %d%% used. Moving this prompt to another model or tool.":
        "%s %s %d%% 사용. 이 요청을 다른 모델·도구로 옮깁니다.",
    "%s: %s %d%% used. Handoff memo saved and kept up to date: %s  If you get stuck, run limithop next.":
        "%s %s %d%% 사용. 인계 메모를 저장했고 계속 갱신합니다: %s  막히면 limithop next 를 실행하세요.",
    "%s: %s %d%% used. From %d%% on, work is moved or a handoff memo is kept.":
        "%s %s %d%% 사용. %d%%부터 전환하거나 인계 메모를 남깁니다.",
    "AI usage: ":
        "AI 사용량: ",
    "Skipped (unexpected format): %s":
        "건너뜀(형식이 예상과 다름): %s",
    "Skipped (invalid JSON): %s":
        "건너뜀(JSON 오류): %s",
    "Unchanged: %s":
        "그대로: %s",
    "Could not write (%s): %s":
        "쓰지 못함(%s): %s",
    "Hook added":
        "훅 추가",
    "Hook removed":
        "훅 제거",
    "Continue the work that was interrupted by a usage limit. Check the current state of the files first.":
        "한도 때문에 중단된 작업을 이어서 해 줘. 먼저 현재 파일 상태를 확인해.",
    "Read %s to understand the work in progress. Check the current state of the files first.\n\n%s":
        "%s 를 읽고 하던 일의 맥락을 파악해. 먼저 현재 파일 상태를 확인해.\n\n%s",
    "Continue the interrupted work.":
        "중단된 작업을 이어서 해 줘.",
    "If there is work left, continue it. If not, just tell me where things stand.":
        "남은 일이 있으면 이어서 해 주고, 없으면 현재 상태만 알려 줘.",
    "\r  Hopping in %2ds. Enter: now · n: cancel ":
        "\r  %2d초 뒤 전환합니다. Enter 바로 전환 · n 취소 ",
    "Run limithop next in that folder.":
        "그 폴더에서 limithop next 를 실행하세요.",
    "[limithop] With %s, limithop cannot follow this session, so automatic switching is off for this run.":
        "[limithop] %s 를 쓰면 limithop 이 이 세션을 따라갈 수 없어 이번 실행에서는 자동 전환을 끕니다.",
    "[limithop] An argument cannot be kept on relaunch, so automatic switching is off for this run.":
        "[limithop] 다시 띄울 때 유지할 수 없는 인자가 있어 이번 실행에서는 자동 전환을 끕니다.",
    "[limithop] %s Returning to the original session.":
        "[limithop] %s 원래 세션으로 돌아갑니다.",
    "  Your pending prompt:\n\n%s\n":
        "  보내려던 요청:\n\n%s\n",
    "Could not start %s: %s":
        "%s 를 시작하지 못했습니다: %s",
    "Could not start %s (%s).":
        "%s 를 시작하지 못했습니다(%s).",
    "%s ended right away (code %d).":
        "%s 가 바로 끝났습니다(코드 %d).",
    "[limithop] %s\n  Next: %s (%d%% used)":
        "[limithop] %s\n  다음: %s (사용 %d%%)",
    "Too many switches within 10 minutes. Choose yourself with limithop next.":
        "10분 안에 너무 자주 전환되었습니다. limithop next 로 직접 고르세요.",
    "  Arguments given only to this run are not carried over to another tool: %s":
        "  이 실행에만 준 인자는 다른 도구로 옮겨지지 않습니다: %s",
    "AI switched: ":
        "AI 자동 전환: ",
    "Cancelled.":
        "취소했습니다.",
    "Could not write the handoff memo (%s).":
        "인계 메모를 쓰지 못했습니다(%s).",
    "Use on or off: %s":
        "on 또는 off 로 적어 주세요: %s",
    "%s must be a number: %s":
        "%s 는 숫자여야 합니다: %s",
    "Unknown key: %s":
        "없는 항목입니다: %s",
    "This key cannot be changed: %s":
        "바꿀 수 없는 항목입니다: %s",
    "Another model on the same account":
        "같은 계정의 다른 모델",
    "%s (sends your work to %s)":
        "%s (%s 에 작업 내용 전송)",
    "%s is not installed.":
        "%s 가 설치되어 있지 않습니다.",
    "%s needs to log in.":
        "%s 로그인이 필요합니다.",
    "[%s] Login needed. Log in to this account in the browser.":
        "[%s] 로그인이 필요합니다. 브라우저에서 이 계정으로 로그인하세요.",
    "Expected account %s but got: %s":
        "로그인된 계정이 %s 이 아닙니다: %s",
    "not logged in":
        "로그인 안 됨",
    "You asked to hop.":
        "전환을 요청하셨습니다.",
    "MCP server added":
        "MCP 서버 등록",
    "MCP server removed":
        "MCP 서버 등록 해제",
    "MCP server unchanged":
        "MCP 서버 변경 실패 또는 없음",
    "Nothing to remove.":
        "해제할 것이 없습니다.",
    "MCP server; install or remove registers it with your tools":
        "MCP 서버. install, remove 로 도구에 등록하거나 해제",
    "menubar must be one of %s.":
        "menubar 는 %s 중 하나여야 합니다.",
    "Menu bar shows":
        "상단바에 표시",
    "Numbers":
        "숫자",
    "Logo":
        "로고",
    "Logo and numbers":
        "로고와 숫자",
    "Open a new session":
        "새 세션 열기",
    "Home folder":
        "홈 폴더",
    "Open sessions in":
        "여는 앱",
    "open a new session of an account in a terminal app":
        "계정의 새 세션을 터미널 앱에 열기",
    "folder to start in (default: this one)":
        "시작할 폴더 (기본: 현재 폴더)",
    "iterm, herdr, terminal or one of your launchers":
        "iterm, herdr, terminal 또는 직접 정의한 런처",
    "No such folder: %s":
        "없는 폴더입니다: %s",
    "Cannot open with %s (available: %s)":
        "%s 로 열 수 없습니다 (사용 가능: %s)",
    "Could not open with %s: %s":
        "%s 로 열지 못했습니다: %s",
    "launchers maps a name (letters, digits, - and _) to a command.":
        "launchers 는 이름(글자·숫자·-·_)과 명령의 짝이어야 합니다.",
    "Unknown launcher: %s":
        "알 수 없는 런처입니다: %s",
    "The config must be a JSON object.":
        "설정은 JSON 객체여야 합니다.",
    "%s: an account must be a JSON object.":
        "%s: 계정은 JSON 객체여야 합니다.",
    "fallback_model maps a tool to a model name.":
        "fallback_model 은 도구와 모델 이름의 짝이어야 합니다.",
    "contexts maps a name to a JSON object.":
        "contexts 는 이름과 JSON 객체의 짝이어야 합니다.",
    "%s: %s must be a list of text.":
        "%s: %s 는 문자열 목록이어야 합니다.",
    "%s: %s %d%% used. Could not save the handoff memo. If you get stuck, run limithop next.":
        "%s: %s %d%% 사용. 인계 메모를 저장하지 못했습니다. 막히면 limithop next 를 실행하세요.",
    "[limithop] Could not share the main profile with this account (%s).":
        "[limithop] 기본 프로필을 이 계정과 공유하지 못했습니다 (%s).",
    "[limithop] Starting %s without supervision (no hopping) until the config is fixed.":
        "[limithop] 설정을 고칠 때까지 %s 를 감시 없이 실행합니다 (전환 안 함).",
    "To start the tool without limithop, with its default login: command %s":
        "limithop 없이 기본 로그인으로 도구를 실행하려면: command %s",
    "[limithop] Could not create the run folder (%s). Starting without automatic switching.":
        "[limithop] 실행 폴더를 만들지 못했습니다 (%s). 자동 전환 없이 시작합니다.",
    "Could not hop (%s).":
        "전환하지 못했습니다 (%s).",
    "warn, switch and countdown must be numbers.":
        "warn, switch, countdown 은 숫자여야 합니다.",
    "auto_switch must be true or false.":
        "auto_switch 는 true 또는 false 여야 합니다.",
    "handoff_dir must be text.":
        "handoff_dir 은 문자열이어야 합니다.",
    "%s: dir and email must be text, and args a list of text.":
        "%s: dir 과 email 은 문자열, args 는 문자열 목록이어야 합니다.",
    "limithop did not hop to %s":
        "limithop 이 %s 로 전환하지 않았습니다",
    "The config changed, so hopping is off until you restart this session. Type your prompt again; it is also shown when this session ends.":
        "설정이 바뀌어 이 세션을 다시 시작할 때까지 전환하지 않습니다. 요청을 다시 입력하세요. 세션이 끝날 때도 보여 드립니다.",
    "The config changed, so hopping is off until you restart this session.":
        "설정이 바뀌어 이 세션을 다시 시작할 때까지 전환하지 않습니다.",
    "Cannot open a folder with control characters in its name: %s":
        "이름에 제어 문자가 있는 폴더는 열 수 없습니다: %s",
    "Not listed: this repository could not be checked safely.":
        "표시 안 함: 이 저장소를 안전하게 확인할 수 없었습니다.",
    "Not listed: this repository has filters of its own.":
        "표시 안 함: 이 저장소에 자체 필터가 있습니다.",
    "exit code %d":
        "종료 코드 %d",
    "no output":
        "출력 없음",
    "not since they were last written → trust them again in /hooks, then send a prompt there":
        "마지막으로 쓴 뒤 실행된 적 없음 → /hooks 에서 다시 신뢰한 뒤 거기서 요청을 한 번 보내세요",
    "in %s":
        "%s 에 있음",
    "limithop cannot set up fish. To use the account names as commands, add to ~/.config/fish/config.fish:":
        "fish 는 자동으로 설정하지 못합니다. 계정 이름을 명령으로 쓰려면 ~/.config/fish/config.fish 에 추가하세요:",
    "\nThese files will be changed. What is in them stays, and originals are backed up.":
        "\n다음 파일을 바꿉니다. 기존 내용은 그대로 두고 원본은 백업합니다.",
    "To use the account names as commands, add this line to your shell file (%s):":
        "계정 이름을 명령으로 쓰려면 셸 설정 파일(%s)에 다음 줄을 추가하세요:",
    "%s shell line: %s":
        "%s 셸 설정 줄: %s",
    "In codex, type /hooks and trust the limithop hooks. Codex skips them until you do.":
        "codex 에서 /hooks 를 입력해 limithop 훅을 신뢰하세요. 신뢰하기 전에는 Codex 가 훅을 건너뜁니다.",
    "Change them? (Y/n, h: hooks only) ":
        "바꿀까요? (Y/n, h: 훅만) ",
    "not in %s → run limithop init":
        "%s 에 없음 → limithop init 실행",
    "Your shell file has its own limithop line, so it was left alone: %s":
        "셸 설정에 직접 쓴 limithop 줄이 있어 그대로 두었습니다: %s",
    "create the config, add hooks and the shell line":
        "설정 생성, 훅과 셸 설정 줄 추가",
    "Shell line removed: %s":
        "셸 설정 줄 삭제: %s",
    "Or, after asking the user: limithop init --yes --shell":
        "또는 사용자에게 확인한 뒤: limithop init --yes --shell",
    "Next: open a new terminal and run %s":
        "다음: 새 터미널을 열고 %s 를 실행하세요",
    "Change them? (Y/n) ":
        "바꿀까요? (Y/n) ",
    "Remove the limithop line from your shell config to finish.":
        "마무리하려면 셸 설정에서 limithop 줄을 지우세요.",
    "Projects":
        "프로젝트",
    "a hand-written one for %s, not checked":
        "%s 용으로 직접 쓴 줄이 있음 (확인하지 않음)",
    "with --yes: also add the line to your shell file":
        "--yes 와 함께: 셸 설정 파일에 줄도 추가",
    "no permission":
        "권한 없음",
    "%s covers everything in your home folder. Allow it for all of that? (y/N)":
        "%s 는 홈 폴더 전체를 포함합니다. 전부 허용할까요? (y/N)",
    "Config and records were kept: %s":
        "설정과 기록은 남겨 두었습니다: %s",
    "  %s  (limithop hooks)":
        "  %s  (limithop 훅)",
    "an old one in %s → run limithop init":
        "%s 에 옛 줄이 있음 → limithop init 실행",
    "Shell file updated: %s":
        "셸 설정 파일 수정: %s",
    "Folders that are not listed never send work to another tool on their own.":
        "적지 않은 폴더의 작업은 다른 도구로 저절로 보내지 않습니다.",
    "Your shell file (%s) has an older limithop line. Replace it with:":
        "셸 설정 파일(%s)에 옛 limithop 줄이 있습니다. 다음 줄로 바꾸세요:",
    "Next: if that line works, open a new terminal and run %s":
        "다음: 그 줄이 동작하면 새 터미널을 열고 %s 를 실행하세요",
    "Backups of changed files are in %s":
        "바꾼 파일의 백업: %s",
    "a here-document is still open there":
        "그 위치에 닫히지 않은 here-document 가 있습니다",
    "  %s  (limithop settings)":
        "  %s  (limithop 설정)",
    "line %d leaves the shell before the end (return, exit or exec)":
        "%d번째 줄에서 셸이 끝까지 읽기 전에 빠져나갑니다 (return, exit, exec)",
    "it has too many return, exit or exec lines to check":
        "return, exit, exec 줄이 너무 많아 확인할 수 없습니다",
    "  %s  (replaces the old limithop line with this one)":
        "  %s  (옛 limithop 줄을 다음 줄로 바꿈)",
    "In which folders? (for example ~/code, ~/work; Enter for none)":
        "어느 폴더에서 허용할까요? (예: ~/code, ~/work, 없으면 Enter)",
    "limithop did not change your shell file (%s): %s.":
        "셸 설정 파일(%s)을 바꾸지 않았습니다: %s.",
    "To do it yourself, add this line:":
        "직접 하려면 다음 줄을 추가하세요:",
    "  %s  (adds this line)":
        "  %s  (다음 줄을 추가)",
    "~/.zshenv sets ZDOTDIR, so zsh may not read this file":
        "~/.zshenv 가 ZDOTDIR 을 정하고 있어 zsh 가 이 파일을 읽지 않을 수 있습니다",
    "it changed meanwhile":
        "그사이에 내용이 바뀌었습니다",
    "No shell command for the account %s: the shell uses that name itself. Start it with: limithop run %s":
        "%s 계정은 셸 명령을 만들지 않습니다. 셸이 이미 쓰는 이름입니다. 실행: limithop run %s",
    "%s could not check it (%s)":
        "%s 로 확인하지 못했습니다 (%s)",
    "its attributes could not be kept":
        "파일 속성을 보존할 수 없습니다",
    "MCP server not registered (optional: limithop mcp install)":
        "MCP 서버 미등록 (선택: limithop mcp install 을 실행하면 대화 중에 사용량을 묻거나 전환을 시킬 수 있습니다)",
    "%s -n finds a syntax error in it":
        "%s -n 이 문법 오류를 찾았습니다",
    "it belongs to another user":
        "다른 사용자의 파일입니다",
    "it cannot be read (%s)":
        "읽을 수 없습니다 (%s)",
    "it ends in the middle of a line or command (a trailing backslash, &&, | or carriage return)":
        "줄이나 명령이 끝나지 않은 채 파일이 끝납니다 (끝의 백슬래시, &&, |, CR)",
    "There is no context yet. Run limithop init: it asks which tool may continue your work, and in which folders.":
        "아직 컨텍스트가 없습니다. limithop init 을 실행하면 어느 도구가 어느 폴더에서 이어서 일할지 묻습니다.",
    "  %s  (turns off an old limithop line)":
        "  %s  (옛 limithop 줄을 끔)",
    "%s is needed to check it and was not found":
        "확인에 필요한 %s 를 찾지 못했습니다",
    "Next: after adding the line above, open a new terminal and run %s":
        "다음: 위의 줄을 추가한 뒤 새 터미널을 열고 %s 를 실행하세요",
    "No answer, so nothing was changed. Run limithop init in a terminal, or limithop init --yes.":
        "답이 없어 아무것도 바꾸지 않았습니다. 터미널에서 limithop init 을 실행하거나 limithop init --yes 를 쓰세요.",
    "the result would not pass %s -n":
        "바꾼 결과가 %s -n 검사를 통과하지 못합니다",
    "Nothing was changed. Run limithop init again when you are ready.":
        "아무것도 바꾸지 않았습니다. 준비되면 limithop init 을 다시 실행하세요.",
    "Shell line turned off: %s":
        "셸 설정 줄을 껐습니다: %s",
    "in %s, but not active in this terminal: open a new one":
        "%s 에 있지만 이 터미널에는 적용되지 않았습니다. 새 터미널을 여세요",
    "[limithop] Could not check %s (%s). This session may not be able to hop.":
        "[limithop] %s 를 확인하지 못했습니다 (%s). 이 세션은 전환이 안 될 수 있습니다.",
    "When a limit is near, limithop can continue your work in another tool. Which may take over, in the order to try? %s.\nThe company gets your request and a summary of the session, and its tool can read the full transcript. (names, all, Enter for none)":
        "한도가 가까워지면 하던 일을 다른 도구에서 이어서 할 수 있습니다. 어느 도구로 넘겨도 될까요? 시도할 순서대로 고르세요: %s.\n요청과 세션 요약이 그 회사로 전송되고, 그 도구가 전체 대화 기록도 읽을 수 있습니다. (이름, all, 없으면 Enter)",
    "Not one of these names: %s. Type names from the list, all, or just Enter.":
        "목록에 없는 이름입니다: %s. 목록의 이름이나 all 을 입력하거나 그냥 Enter 를 누르세요.",
    "%s are accounts of one service, and limithop never switches between those by itself. Name one account per tool.":
        "%s 는 같은 서비스의 계정입니다. limithop 은 같은 서비스의 계정끼리 스스로 바꾸지 않습니다. 도구마다 계정 하나만 적어 주세요.",
}
