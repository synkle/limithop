# Start the tray at login. Undo with: install-tray.ps1 -Remove
param([switch]$Remove, [ValidateSet('auto', 'wsl', 'native')][string]$Mode = 'auto')
$ErrorActionPreference = 'Stop'
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'limithop.lnk'
if ($Remove) {
    if (Test-Path $link) { Remove-Item $link }
    Write-Host 'Autostart removed. Close a running tray with Quit in its menu.'
    return
}
$exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$run = '-NoProfile -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -Mode {1}' -f (Join-Path $PSScriptRoot 'tray.ps1'), $Mode
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = $exe
$s.Arguments = $run
$s.WindowStyle = 7
$s.Save()
Start-Process $exe -ArgumentList $run -WindowStyle Hidden
Write-Host 'The tray is running. If you cannot see it, click ^ on the taskbar and drag the icon out.'
