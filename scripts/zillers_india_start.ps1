<#
.SYNOPSIS
  (Re)start ZILLERS India on this computer only: the terminal (http://127.0.0.1:<Port>), the chart feed and,
  when configured in .env, the Telegram bot. The terminal listens on 127.0.0.1 only; nothing is published.
  Ollama, which runs the AI debate's model, is started too when it is installed and not running yet.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\zillers_india_start.ps1
#>
param([int]$Port = 8900)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root "work\india-venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

# Restart: stop an older ZILLERS India terminal, chart feed and Telegram bot (identified by their command lines).
# The paper-fleet worker ("india_terminal check --launch") is left running so trading is not interrupted.
function Get-Owner([int]$p) {
  $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($c) { Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" }
}
$owner = Get-Owner $Port
if ($owner) {
  if ($owner.CommandLine -notmatch 'india_terminal') { throw "Port $Port is used by another program ($($owner.Name)). Free it, then run this again." }
  Write-Host "Stopping the older ZILLERS India terminal (process $($owner.ProcessId))"
  Stop-Process -Id $owner.ProcessId -Force
}
Get-CimInstance Win32_Process | Where-Object {
  $_.Name -like 'python*' -and $_.CommandLine -match 'india_terminal\s+(telegram|chartfeed)'
} | ForEach-Object { Write-Host "Stopping $($_.Name) (process $($_.ProcessId))"; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
if (Get-Owner $Port) { throw "Port $Port is still in use; close the old ZILLERS India window and run this again." }

Write-Host "Starting ZILLERS India on http://127.0.0.1:$Port"
Start-Process -FilePath $python -ArgumentList @("-m", "india_terminal", "serve", "--port", $Port) -WorkingDirectory $root

Write-Host "Starting the chart feed (1-minute history and live 30-second bars for the Desk)"
Start-Process -FilePath $python -ArgumentList @("-m", "india_terminal", "chartfeed") -WorkingDirectory $root -WindowStyle Minimized

# Telegram group bot (docs/ZILLERS_INDIA_TELEGRAM.md), when its token and group are configured in .env.
$envFile = Join-Path $root ".env"
$hasBot = (Test-Path $envFile) -and (Select-String -Path $envFile -Pattern '^INDIA_TELEGRAM_BOT_TOKEN=.+' -Quiet) -and
          (Select-String -Path $envFile -Pattern '^INDIA_TELEGRAM_GROUP_ID=-?\d+' -Quiet)
if ($hasBot) {
  Write-Host "Starting the ZILLERS India Telegram bot"
  Start-Process -FilePath $python -ArgumentList @("-m", "india_terminal", "telegram") -WorkingDirectory $root -WindowStyle Minimized
}

# Ollama runs the AI debate's model. START ALL refuses to start the paper fleet without it.
function Test-Ollama {
  try { $null = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:11434/api/version" -TimeoutSec 3; $true } catch { $false }
}
if (-not (Test-Ollama)) {
  $ollama = (Get-Command ollama.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
  if (-not $ollama) { $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
  if (Test-Path $ollama) {
    Write-Host "Starting Ollama for the AI debate"
    $env:OLLAMA_HOST = "127.0.0.1:11434"       # this computer only
    Start-Process -FilePath $ollama -ArgumentList "serve" -WindowStyle Minimized
    for ($i = 0; $i -lt 20 -and -not (Test-Ollama); $i++) { Start-Sleep -Seconds 1 }
    if (-not (Test-Ollama)) { Write-Warning "Ollama does not answer yet. RUN CHECKS on the System page shows when it does." }
  } else {
    Write-Warning "Ollama is not installed (https://ollama.com). The paper fleet needs it for the AI debate."
  }
}
