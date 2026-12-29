<#
.SYNOPSIS
  Runs at Windows login (Startup folder shortcut "ZILLERS India"): starts the terminal, the chart feed and
  the Telegram bot, and on NSE weekdays opens the FYERS login when today's token has expired.
  Starting the paper fleet stays a click on the System page (PAPER -> RUN CHECKS -> START ALL).
  Log: work\autostart.log.   Remove autostart: scripts\zillers_india_autostart_install.ps1 -Remove
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\zillers_india_autostart.ps1 -DryRun
#>
param([switch]$DryRun)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$log = Join-Path $root "work\autostart.log"
$python = Join-Path $root "work\india-venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
function Log($m) { $line = "{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $m; Add-Content -Path $log -Value $line -Encoding utf8; Write-Host $line }

Log "---- ZILLERS India autostart $(if ($DryRun) { '(dry run)' })"

# 1. Network (FYERS and Telegram need it): wait up to 3 minutes.
$online = $false
for ($i = 0; $i -lt 36 -and -not $online; $i++) {
  try { $null = [System.Net.Dns]::GetHostAddresses("api.telegram.org"); $online = $true } catch { Start-Sleep -Seconds 5 }
}
Log "network: $(if ($online) { 'online' } else { 'offline after 3 min (starting anyway; the bot retries)' })"

# 2. Ollama (started by its own login item) for the LLM debate: wait up to 2 minutes, never fatal.
$ollama = $false
for ($i = 0; $i -lt 24 -and -not $ollama; $i++) {
  try { $null = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:11434/api/version" -TimeoutSec 3; $ollama = $true } catch { Start-Sleep -Seconds 5 }
}
Log "ollama: $(if ($ollama) { 'running' } else { 'not running yet (the launcher starts it)' })"

# 3. Terminal + chart feed + Telegram bot (the launcher replaces any older instance; the paper fleet keeps running).
if ($DryRun) {
  Log "would run: scripts\zillers_india_start.ps1"
} else {
  try {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "zillers_india_start.ps1") *>> $log
    Log "launcher finished (exit $LASTEXITCODE)"
  } catch { Log "launcher failed: $($_.Exception.Message)" }
}

# 4. FYERS token: on weekdays, open the login window when it is missing, expired or about to expire.
$weekday = (Get-Date).DayOfWeek -notin @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday)
$status = (& $python -m india_terminal token 2>&1 | Out-String).Trim()
$needLogin = $LASTEXITCODE -ne 0
Log $status
if ($needLogin -and $weekday) {
  if ($DryRun) { Log "would open the FYERS login window" }
  else {
    Log "opening the FYERS login window"
    $cmd = "Set-Location '$($root -replace "'", "''")'; `$host.UI.RawUI.WindowTitle = 'ZILLERS India - FYERS login'; " +
           "Write-Host 'Log in to FYERS in the browser that opens (today''s token has expired).' -ForegroundColor Cyan; " +
           "& '$($python -replace "'", "''")' scripts\connect_fyers.py; Write-Host 'Done. The fleet picks up the new token by itself. You can close this window.'"
    Start-Process powershell -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command", $cmd)
  }
}

# 5. Trading days before the close: open the System page for START ALL.
if ($weekday -and (Get-Date).Hour -lt 16) {
  if ($DryRun) { Log "would open http://127.0.0.1:8900/system" } else { Start-Process "http://127.0.0.1:8900/system" }
}
Log "autostart done"
