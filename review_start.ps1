#Requires -Version 5.1
<#
  Adaptive Assurance - Review Startup Script
  Starts: 1) run.py on 127.0.0.1:8501   2) ngrok tunnel to public HTTPS URL
  Run once before your review. Keep all three windows open.
  Public URL: https://humble-reversal-jolt.ngrok-free.dev
  Ollama port 11434 is never exposed.
#>

$ErrorActionPreference = "Stop"
$APP_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$VENV_PY = Join-Path $APP_DIR ".venv\Scripts\python.exe"
$RUN_PY  = Join-Path $APP_DIR "run.py"
$NGROK   = "C:\Users\K BHARAGAVA RAM\AppData\Local\Microsoft\WinGet\Packages\Ngrok.Ngrok_Microsoft.Winget.Source_8wekyb3d8bbwe\ngrok.exe"
$DOMAIN  = "humble-reversal-jolt.ngrok-free.dev"
$LOCAL   = "http://127.0.0.1:8501"
$PUBLIC  = "https://$DOMAIN"

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  Adaptive Assurance - Review Setup" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

# --- 1. Preflight: check .venv ---
if (-not (Test-Path $VENV_PY)) {
    Write-Host "[ERROR] .venv not found at: $VENV_PY" -ForegroundColor Red
    Write-Host "        Fix: python -m venv .venv"
    Write-Host "        Then: .venv\Scripts\python.exe -m pip install -r requirements.txt"
    Read-Host "Press Enter to exit"
    exit 1
}

# --- 2. Preflight: check ngrok ---
if (-not (Test-Path $NGROK)) {
    $ngrokOnPath = (Get-Command ngrok -ErrorAction SilentlyContinue).Source
    if ($ngrokOnPath) {
        $NGROK = $ngrokOnPath
    } else {
        Write-Host "[ERROR] ngrok.exe not found." -ForegroundColor Red
        Write-Host "        Fix: winget install Ngrok.Ngrok"
        Read-Host "Press Enter to exit"
        exit 1
    }
}

# --- 3. Clear port 8501 and any leftover ngrok ---
Write-Host ""
Write-Host "[1/4] Clearing port 8501 and any previous ngrok..." -ForegroundColor Yellow
Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Get-Process -Name ngrok -ErrorAction SilentlyContinue |
    Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

# --- 4. Start run.py in its own persistent PowerShell window ---
# Use -EncodedCommand so paths with spaces are passed safely to the child shell.
Write-Host "[2/4] Starting Adaptive Assurance server..." -ForegroundColor Yellow
$pyCmd   = "Set-Location -LiteralPath '$APP_DIR'; & '$VENV_PY' '$RUN_PY'"
$pyEnc   = [System.Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($pyCmd))
Start-Process -FilePath "powershell.exe" `
    -ArgumentList "-NoProfile", "-NoExit", "-EncodedCommand", $pyEnc `
    -WorkingDirectory $APP_DIR

# Wait up to 30 s for the server to be ready
Write-Host "      Waiting for server on port 8501..." -NoNewline
$serverReady = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $r = Invoke-WebRequest -Uri "$LOCAL/api/health" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $serverReady = $true; break }
    } catch {
        # still starting - keep waiting
    }
    Write-Host "." -NoNewline
}
Write-Host ""
if (-not $serverReady) {
    Write-Host "[ERROR] Server did not respond on port 8501 within 30 s." -ForegroundColor Red
    Write-Host "        Check the Python terminal window for errors."
    Read-Host "Press Enter to exit"
    exit 1
}
Write-Host "      Server is UP at $LOCAL" -ForegroundColor Green

# --- 5. Start ngrok tunnel in its own persistent PowerShell window ---
# Exposes ONLY 127.0.0.1:8501. Ollama (11434) is never mentioned.
Write-Host "[3/4] Starting ngrok tunnel..." -ForegroundColor Yellow
$ngCmd   = "& '$NGROK' http --url=$DOMAIN $LOCAL"
$ngEnc   = [System.Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($ngCmd))
Start-Process -FilePath "powershell.exe" `
    -ArgumentList "-NoProfile", "-NoExit", "-EncodedCommand", $ngEnc

# Wait up to 15 s for the tunnel to register
Write-Host "      Waiting for ngrok tunnel..." -NoNewline
$tunnelReady = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp  = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2
        $found = $resp.tunnels | Where-Object { $_.public_url -like "*$DOMAIN*" }
        if ($found) { $tunnelReady = $true; break }
    } catch {
        # ngrok not ready yet
    }
    Write-Host "." -NoNewline
}
Write-Host ""
if ($tunnelReady) {
    Write-Host "      Tunnel is LIVE: $PUBLIC" -ForegroundColor Green
} else {
    Write-Host "[WARN] Tunnel status unconfirmed - check the ngrok terminal window." -ForegroundColor Yellow
}

# --- 6. Open browser ---
Write-Host "[4/4] Opening browser at public URL..." -ForegroundColor Yellow
Start-Process $PUBLIC

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  READY FOR REVIEW" -ForegroundColor Green
Write-Host "  Public URL : $PUBLIC" -ForegroundColor Green
Write-Host "  Local URL  : $LOCAL" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Keep this window and BOTH the Python and ngrok windows open."
Write-Host "To stop the review: close all three terminal windows."
Write-Host ""
Read-Host "Press Enter to close this launcher"
