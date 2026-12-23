<#
.SYNOPSIS
  ZILLERS India trading-day start: renew the FYERS token, then (re)start the terminal, chart feed and Telegram bot.
  Starting the paper fleet stays your own click (System -> PAPER -> RUN CHECKS -> START ALL).
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\zillers_india_morning.ps1
#>
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = Join-Path $root "work\india-venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

Write-Host "1/3  Renewing the FYERS token (log in in the browser window that opens)..." -ForegroundColor Cyan
& $python scripts\connect_fyers.py
if ($LASTEXITCODE -ne 0) { throw "FYERS login did not complete. Run this script again." }

Write-Host "2/3  Starting ZILLERS India, the chart feed and the Telegram bot..." -ForegroundColor Cyan
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "zillers_india_start.ps1")

Write-Host "3/3  Your turn: open http://127.0.0.1:8900/system and sign in." -ForegroundColor Cyan
Write-Host "     - If the fleet shows RUNNING in OBSERVE, press STOP FLEET first."
Write-Host "     - Choose PAPER, press RUN CHECKS (all must pass), then START ALL before 09:15 IST."
Write-Host "     Paper trading on live FYERS prices only: live order routing stays locked."
Start-Process "http://127.0.0.1:8900/system"
