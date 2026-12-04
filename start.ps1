$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Test-Ollama {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 3
        return $r.StatusCode -eq 200
    } catch {
        return $false
    }
}

$ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (-not (Test-Path $ollama)) {
    $ollama = "ollama"
}

if (-not (Test-Ollama)) {
    Write-Host "Starting Ollama..."
    if (Test-Path (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe")) {
        Start-Process (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe")
    } else {
        Start-Process "ollama" -ErrorAction SilentlyContinue
    }
    $ready = $false
    foreach ($i in 1..40) {
        Start-Sleep -Seconds 1
        if (Test-Ollama) { $ready = $true; break }
    }
    if (-not $ready) {
        Write-Host "Ollama did not start. Open Ollama from the Start menu, wait 10 seconds, run start.bat again."
        exit 1
    }
}

Write-Host "Ollama is up."
$tags = (Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 5).models | ForEach-Object { $_.name }
if (-not ($tags | Where-Object { $_ -like "*1.5b*" -or $_ -like "*3b*" })) {
    Write-Host "No small local model found. Pulling qwen2.5:1.5b (one-time, ~1 GB)..."
    & $ollama pull qwen2.5:1.5b
}

$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "Missing .venv. Run: python -m venv .venv ; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 1
}
& $py --version *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Broken .venv. Recreate it with: python -m venv .venv ; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 1
}

Get-NetTCPConnection -LocalPort 8501 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

Write-Host "Open http://127.0.0.1:8501  (leave this window open)"
Start-Job -ScriptBlock {
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:8501/api/health" -UseBasicParsing -TimeoutSec 2
            if ($r.StatusCode -eq 200) {
                Start-Process "http://127.0.0.1:8501"
                break
            }
        } catch {}
    }
} | Out-Null
& $py run.py
