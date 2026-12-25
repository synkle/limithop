# Windows tray for limithop: usage display and settings. Runs on the built-in PowerShell 5.1 or later.
# The limithop command does the work. This only shows its JSON output.
param(
    [ValidateSet('auto', 'wsl', 'native')][string]$Mode = 'auto',
    [switch]$NoGui  # for tests: load the functions only
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

# ---------- messages ----------

$Korean = @{
    'Python 3.9 or later is required.' = '파이썬 3.9 이상이 필요합니다.'
    'no data (check login)' = '값 없음(로그인 확인)'
    'lookup failed' = '조회 실패'
    'Automatic switching' = '자동 전환'
    'Warn at' = '경고 기준'
    'Switch at' = '전환 기준'
    '{0}: where to hop automatically' = '{0}: 자동으로 넘어갈 곳'
    'Refresh now' = '지금 새로고침'
    'Open config file' = '설정 파일 열기'
    'Quit' = '끝내기'
    '{0}: {1}% used' = '{0} {1}% 사용'
    'needs attention' = '확인 필요'
    'AI usage' = 'AI 사용량'
    'Could not change the setting' = '설정을 바꾸지 못했습니다'
    'unknown error' = '알 수 없는 오류'
    'Could not run limithop.' = 'limithop 을 실행하지 못했습니다.'
    'loading' = '조회 중'
}
$script:Lang = (Get-UICulture).TwoLetterISOLanguageName  # replaced by the config's language after the first lookup
function T([string]$s) { if ($script:Lang -eq 'ko' -and $Korean.ContainsKey($s)) { $Korean[$s] } else { $s } }

# ---------- calling limithop ----------

function ConvertTo-ShArg([string]$s) { "'" + $s.Replace("'", "'\''") + "'" }

function ConvertTo-WinArg([string]$s) {
    if ($s -notmatch '[\s"]' -and $s -ne '') { return $s }
    '"' + ($s -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function Get-RelayCommand([string]$mode, [string[]]$relayArgs) {
    if ($mode -eq 'wsl') {
        $line = 'PATH=$HOME/.local/bin:$PATH; exec limithop ' + (($relayArgs | ForEach-Object { ConvertTo-ShArg $_ }) -join ' ')
        return @{ File = 'wsl.exe'; Arguments = '-e sh -lc ' + (ConvertTo-WinArg $line) }
    }
    $py = Get-Command py, python -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $py) { throw (T 'Python 3.9 or later is required.') }
    # -I keeps the current folder and PYTHON* variables out; the checkout is passed as an argument instead
    $start = @('-I', '-B', '-X', 'utf8', '-c', 'import sys; sys.path.insert(0, sys.argv.pop(1)); from limithop.cli import main; sys.exit(main())', (Join-Path $Root 'src'))
    @{ File = $py.Source; Arguments = (($start + $relayArgs) | ForEach-Object { ConvertTo-WinArg $_ }) -join ' ' }
}

function Start-Relay([string]$mode, [string[]]$relayArgs) {
    $c = Get-RelayCommand $mode $relayArgs
    $i = New-Object System.Diagnostics.ProcessStartInfo $c.File, $c.Arguments
    $i.UseShellExecute = $false
    $i.CreateNoWindow = $true
    $i.RedirectStandardOutput = $true
    $i.RedirectStandardError = $true
    $i.StandardOutputEncoding = [Text.Encoding]::UTF8
    $i.StandardErrorEncoding = [Text.Encoding]::UTF8
    $p = [System.Diagnostics.Process]::Start($i)
    @{ Process = $p; Out = $p.StandardOutput.ReadToEndAsync(); Err = $p.StandardError.ReadToEndAsync(); Started = Get-Date }
}

function Find-Mode {
    if (Get-Command wsl.exe -ErrorAction SilentlyContinue) {
        $j = Start-Relay 'wsl' @('--version')
        if ($j.Process.WaitForExit(20000) -and $j.Process.ExitCode -eq 0) { return 'wsl' }
    }
    'native'
}

# ---------- content ----------

function Get-Level([int]$used, $settings) {
    if ($used -ge $settings.switch) { 'red' } elseif ($used -ge $settings.warn - 10) { 'orange' } else { 'green' }
}

function Get-MenuModel($d) {
    # Built apart from the GUI so it can be tested: Text, Set (@(key, value)), Checked, Items, Action, Level
    $s = $d.settings
    $m = New-Object System.Collections.ArrayList
    foreach ($a in $d.accounts) {
        $sub = @()
        foreach ($l in $a.limits) {
            $sub += @{ Text = ('{0}  {1}%{2}' -f $l.name, $l.used, $(if ($l.resets) { "  ~ $($l.resets)" })); Level = (Get-Level $l.used $s) }
        }
        $text = if ($null -eq $a.main) { "$($a.name)   $(T 'no data (check login)')" } else { "$($a.name)   $($a.main)%$(if ($a.failed) { '  ' + (T 'lookup failed') })" }
        [void]$m.Add(@{ Text = $text; Items = $sub; Level = $(if ($null -eq $a.main) { 'orange' } else { Get-Level $a.main $s }) })
    }
    [void]$m.Add(@{ Text = '-' })
    [void]$m.Add(@{ Text = (T 'Automatic switching'); Checked = [bool]$s.auto_switch; Set = @('auto_switch', $(if ($s.auto_switch) { 'off' } else { 'on' })) })
    foreach ($t in @(@('warn', (T 'Warn at'), @(60, 70, 80, 85, 90)), @('switch', (T 'Switch at'), @(70, 80, 85, 90, 95)))) {
        $now = [int]$s.($t[0])
        $sub = @($t[2] + $now | Sort-Object -Unique | ForEach-Object { @{ Text = "$_%"; Checked = ($_ -eq $now); Set = @($t[0], "$_") } })
        [void]$m.Add(@{ Text = "$($t[1]) $now%"; Items = $sub })
    }
    foreach ($c in $s.contexts) {
        $sub = @($c.choices | ForEach-Object {
                $on = $c.auto -contains $_.id
                @{ Text = $_.label; Checked = $on; Set = @("auto.$($c.name).$($_.id)", $(if ($on) { 'off' } else { 'on' })) }
            })
        [void]$m.Add(@{ Text = ((T '{0}: where to hop automatically') -f $c.label); Items = $sub })
    }
    [void]$m.Add(@{ Text = '-' })
    foreach ($x in @(@((T 'Refresh now'), 'refresh'), @((T 'Open config file'), 'open'), @((T 'Quit'), 'exit'))) { [void]$m.Add(@{ Text = $x[0]; Action = $x[1] }) }
    , $m.ToArray()
}

function Get-IconAccount($d) {
    # The icon fits one number: the most recently used account
    $a = $d.accounts | Where-Object { $_.name -eq $d.last_account -and $null -ne $_.main } | Select-Object -First 1
    if (-not $a) { $a = $d.accounts | Where-Object { $null -ne $_.main } | Select-Object -First 1 }
    $a
}

function Get-Tip($d) {
    $t = 'AI ' + (($d.accounts | Where-Object { $null -ne $_.main } | ForEach-Object { "$($_.name) $($_.main)" }) -join ' · ')
    if ($t.Length -gt 63) { $t.Substring(0, 62) + '…' } else { $t }  # Windows allows 63 characters
}

function Get-Alerts($d, [hashtable]$told) {
    # Tell only once when an account crosses a threshold
    foreach ($a in $d.accounts) {
        if ($null -eq $a.main) { continue }
        $step = if ($a.main -ge $d.settings.switch) { 2 } elseif ($a.main -ge $d.settings.warn) { 1 } else { 0 }
        if ($told.ContainsKey($a.name) -and $step -gt $told[$a.name]) { ((T '{0}: {1}% used') -f $a.name, $a.main) }
        $told[$a.name] = $step
    }
}

if ($NoGui) { return }

# ---------- GUI ----------

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -Namespace LimitHop -Name Native -MemberDefinition '[DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr h);'
[System.Windows.Forms.Application]::EnableVisualStyles()

$created = $false
$mutex = New-Object System.Threading.Mutex $true, 'limithop-tray', ([ref]$created)
if (-not $created) { exit }  # already running

$Colors = @{ red = [Drawing.Color]::FromArgb(215, 0, 21); orange = [Drawing.Color]::FromArgb(201, 100, 0); green = [Drawing.Color]::FromArgb(36, 138, 61); gray = [Drawing.Color]::Gray }
$script:Mode = $Mode
$script:Job = $null
$script:JobKind = ''
$script:Queue = New-Object System.Collections.Queue
$script:Told = @{}
$script:Data = $null
$script:Next = Get-Date

$tray = New-Object System.Windows.Forms.NotifyIcon
$tray.ContextMenuStrip = New-Object System.Windows.Forms.ContextMenuStrip

function Set-Icon([string]$text, [string]$level) {
    $size = [System.Windows.Forms.SystemInformation]::SmallIconSize.Width
    $bmp = New-Object Drawing.Bitmap $size, $size
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.TextRenderingHint = 'AntiAliasGridFit'
    $brush = New-Object Drawing.SolidBrush $Colors[$level]
    $g.FillRectangle($brush, 0, 0, $size, $size)
    $scale = if ($text.Length -ge 3) { 0.5 } else { 0.68 }
    $font = New-Object Drawing.Font 'Segoe UI', ($size * $scale), ([Drawing.FontStyle]::Bold), ([Drawing.GraphicsUnit]::Pixel)
    $f = New-Object Drawing.StringFormat
    $f.Alignment = 'Center'
    $f.LineAlignment = 'Center'
    $f.FormatFlags = 'NoWrap'
    $g.DrawString($text, $font, [Drawing.Brushes]::White, (New-Object Drawing.RectangleF -2, 0, ($size + 4), $size), $f)
    $h = $bmp.GetHicon()
    $old = $tray.Icon
    $tray.Icon = [Drawing.Icon]::FromHandle($h).Clone()
    [void][LimitHop.Native]::DestroyIcon($h)
    if ($old) { $old.Dispose() }
    $font.Dispose(); $brush.Dispose(); $g.Dispose(); $bmp.Dispose()
}

function Open-Config {
    $path = $script:Data.settings.path
    if ($script:Mode -eq 'wsl') { $path = (& wsl.exe -e wslpath -w $path | Select-Object -First 1).Trim() }
    Start-Process notepad.exe -ArgumentList (ConvertTo-WinArg $path)
}

function Add-Items($target, $items) {
    foreach ($x in $items) {
        if ($x.Text -eq '-') { [void]$target.Add((New-Object System.Windows.Forms.ToolStripSeparator)); continue }
        $i = New-Object System.Windows.Forms.ToolStripMenuItem ($x.Text.Replace('&', '&&'))
        if ($x.Level) { $i.ForeColor = $Colors[$x.Level] }
        $i.Checked = [bool]$x.Checked
        if ($x.Items) { Add-Items $i.DropDownItems $x.Items }
        $i.Tag = $x
        if ($x.Set) { $i.Add_Click({ param($s, $e) $script:Queue.Enqueue([string[]](@('config', 'set') + $s.Tag.Set)) }) }
        if ($x.Action) {
            $i.Add_Click({
                    param($s, $e)
                    switch ($s.Tag.Action) {
                        'refresh' { $script:Next = Get-Date }
                        'open' { if ($script:Data) { Open-Config } }
                        'exit' { $tray.Visible = $false; [System.Windows.Forms.Application]::Exit() }
                    }
                })
        }
        [void]$target.Add($i)
    }
}

function Set-Menu($items) {
    $tray.ContextMenuStrip.Items.Clear()
    Add-Items $tray.ContextMenuStrip.Items $items
}

function Show-Problem([string]$text) {
    if (-not $script:Data) {
        Set-Icon '!' 'gray'
        Set-Menu @(@{ Text = $text }, @{ Text = '-' }, @{ Text = (T 'Refresh now'); Action = 'refresh' }, @{ Text = (T 'Quit'); Action = 'exit' })
    }
    $tray.Text = 'limithop: ' + (T 'needs attention')
}

function Update-View {
    $d = $script:Data
    $a = Get-IconAccount $d
    if ($a) { Set-Icon "$($a.main)" (Get-Level $a.main $d.settings) } else { Set-Icon '-' 'gray' }
    $tray.Text = Get-Tip $d
    if (-not $tray.ContextMenuStrip.Visible) { Set-Menu (Get-MenuModel $d) }
    $alerts = @(Get-Alerts $d $script:Told)
    if ($alerts) { $tray.ShowBalloonTip(5000, (T 'AI usage'), ($alerts -join "`n"), 'Warning') }
}

# A lookup takes seconds, so only poll for its end and never block the menu
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 300
$timer.Add_Tick({
        try {
            if ($script:Job) {
                if (-not $script:Job.Process.HasExited) {
                    if (((Get-Date) - $script:Job.Started).TotalSeconds -gt 120) { $script:Job.Process.Kill() }
                    return
                }
                $job = $script:Job
                $script:Job = $null
                if ($job.Process.ExitCode -ne 0) {
                    $msg = $job.Err.Result.Trim()
                    if ($script:JobKind -eq 'set') { $tray.ShowBalloonTip(5000, (T 'Could not change the setting'), $(if ($msg) { $msg } else { (T 'unknown error') }), 'Error') }
                    else { Show-Problem $(if ($msg) { $msg } else { (T 'Could not run limithop.') }) }
                }
                elseif ($script:JobKind -eq 'set') { $script:Next = Get-Date }
                else { $script:Data = $job.Out.Result | ConvertFrom-Json; $script:Lang = $script:Data.settings.lang; Update-View }
                return
            }
            if ($script:Queue.Count) { $script:JobKind = 'set'; $script:Job = Start-Relay $script:Mode $script:Queue.Dequeue() }
            elseif ((Get-Date) -ge $script:Next) {
                $script:Next = (Get-Date).AddMinutes(5)
                $script:JobKind = 'status'
                $script:Job = Start-Relay $script:Mode @('status', '--json')
            }
        }
        catch { $script:Job = $null; Show-Problem $_.Exception.Message }
    })

Set-Icon '…' 'gray'
$tray.Text = 'limithop: ' + (T 'loading')
Set-Menu @(@{ Text = (T 'loading') }, @{ Text = '-' }, @{ Text = (T 'Quit'); Action = 'exit' })
$tray.Visible = $true
if ($script:Mode -eq 'auto') { $script:Mode = Find-Mode }
$timer.Start()
[System.Windows.Forms.Application]::Run()
$timer.Dispose()
$tray.Dispose()
$mutex.ReleaseMutex()
