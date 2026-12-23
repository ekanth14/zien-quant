<#
.SYNOPSIS
  Add (or with -Remove, delete) the "ZILLERS India" shortcut in your Windows Startup folder, so
  scripts\zillers_india_autostart.ps1 runs each time you log in. Per-user; no administrator rights needed.
#>
param([switch]$Remove)
$startup = [Environment]::GetFolderPath('Startup')
$link = Join-Path $startup "ZILLERS India.lnk"
if ($Remove) {
  if (Test-Path $link) { Remove-Item $link; Write-Host "Removed $link" } else { Write-Host "No ZILLERS India startup shortcut found" }
  return
}
$script = Join-Path $PSScriptRoot "zillers_india_autostart.ps1"
$shell = New-Object -ComObject WScript.Shell
$s = $shell.CreateShortcut($link)
$s.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$s.WorkingDirectory = Split-Path -Parent $PSScriptRoot
$s.WindowStyle = 7
$s.Description = "Start ZILLERS India (terminal, chart feed, Telegram bot) at login"
$s.Save()
Write-Host "Installed $link"
