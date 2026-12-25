# Tests the tray's menu and command building without opening a window.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../windows/tray.ps1') -NoGui
$script:Lang = 'en'
function Assert($ok, $what) { if (-not $ok) { throw "FAILED: $what" }; "ok  $what" }
$d = @'
{"last_account": "codex", "settings": {"path": "/x", "lang": "en", "auto_switch": true, "warn": 80, "switch": 90,
  "contexts": [{"name": "w", "label": "Work", "auto": ["model"], "choices": [{"id": "model", "label": "m"}, {"id": "codex", "label": "c"}]}]},
 "accounts": [{"name": "claude", "main": 85, "failed": false, "limits": [{"name": "week", "used": 85, "resets": "03/10 21:00"}]},
  {"name": "codex", "main": 6, "failed": false, "limits": []}, {"name": "agy", "failed": true}]}
'@ | ConvertFrom-Json
$m = Get-MenuModel $d
Assert ($m[0].Text -match '^claude +85%$' -and $m[0].Level -eq 'orange') 'account row'
Assert ($m[2].Text -match 'no data') 'account without data'
$auto = $m | Where-Object { $_.Text -eq 'Automatic switching' }
Assert ($auto.Checked -and ($auto.Set -join ' ') -eq 'auto_switch off') 'toggle'
$work = $m | Where-Object { $_.Text -like 'Work:*' }
Assert (($work.Items[1].Set -join ' ') -eq 'auto.w.codex on' -and -not $work.Items[1].Checked) 'context choice'
Assert ((Get-IconAccount $d).name -eq 'codex') 'icon shows the last used account'
$told = @{}
Assert (@(Get-Alerts $d $told).Count -eq 0) 'no alert at start'
$d.accounts[0].main = 92
Assert (@(Get-Alerts $d $told).Count -eq 1 -and @(Get-Alerts $d $told).Count -eq 0) 'one alert per threshold'
Assert ((Get-RelayCommand 'wsl' @('config', "it's")).Arguments -eq '-e sh -lc "PATH=$HOME/.local/bin:$PATH; exec limithop ''config'' ''it''\''''s''"') 'wsl quoting'
if (Get-Command py, python -ErrorAction SilentlyContinue) {
    $native = (Get-RelayCommand 'native' @('status', '--json')).Arguments
    Assert ($native -like '-I -B -X utf8 -c "import sys; sys.path.insert(0, sys.argv.pop(1)); *" *src* status --json' -and $native -notmatch ' -m ') 'native start is isolated'
}
$script:Lang = 'ko'
Assert ((Get-MenuModel $d)[0].Text -and (T 'Quit') -ne 'Quit') 'korean'
