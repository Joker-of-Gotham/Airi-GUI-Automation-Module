# ====================================================================
#  LocalVision - One-Click Startup Script
#  Usage:  powershell -ExecutionPolicy Bypass -File start.ps1
#          or right-click -> "Run with PowerShell"
# ====================================================================
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host ""
Write-Host "  ================================================" -ForegroundColor Cyan
Write-Host "       LocalVision Task Agent  v0.1.0" -ForegroundColor Cyan
Write-Host "  ================================================" -ForegroundColor Cyan
Write-Host ""

# -- Step 1: Check Python --
Write-Host "[1/5] Checking Python..." -ForegroundColor Yellow
try {
    $pyVer = python --version 2>&1
    Write-Host "  OK  $pyVer" -ForegroundColor Green
} catch {
    Write-Host "  FAIL  Python not found. Please install Python >= 3.11" -ForegroundColor Red
    Read-Host "Press Enter to exit"
    exit 1
}

# -- Step 2: Install dependencies --
Write-Host "[2/5] Checking dependencies..." -ForegroundColor Yellow
$checkPkg = python -c "import fastapi, httpx, openpyxl, rich, playwright" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ...  Installing dependencies (first run may take a minute)" -ForegroundColor DarkYellow
    pip install -e . --quiet 2>&1 | Out-Null
    Write-Host "  ...  Installing Playwright browsers" -ForegroundColor DarkYellow
    python -m playwright install chromium --with-deps 2>&1 | Out-Null
    Write-Host "  OK  Dependencies installed" -ForegroundColor Green
} else {
    Write-Host "  OK  All packages present" -ForegroundColor Green
}

# -- Step 3: Check Ollama --
Write-Host "[3/5] Checking Ollama..." -ForegroundColor Yellow
$ollamaRunning = $false
try {
    $resp = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 3 -ErrorAction SilentlyContinue
    $ollamaRunning = $true
    Write-Host "  OK  Ollama is running" -ForegroundColor Green
} catch {
    Write-Host "  ...  Starting Ollama service" -ForegroundColor DarkYellow
    try {
        $ollamaPath = Get-Command ollama -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
        if ($ollamaPath) {
            Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
            Start-Sleep -Seconds 3
            # Poll until ready
            for ($i = 0; $i -lt 10; $i++) {
                try {
                    Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 2 -ErrorAction SilentlyContinue | Out-Null
                    $ollamaRunning = $true
                    break
                } catch {
                    Start-Sleep -Seconds 2
                }
            }
        }
    } catch {}
    if ($ollamaRunning) {
        Write-Host "  OK  Ollama started" -ForegroundColor Green
    } else {
        Write-Host "  WARN  Ollama not found. Please install from https://ollama.com" -ForegroundColor Red
        Write-Host "         The TUI will retry connection on startup." -ForegroundColor DarkYellow
    }
}

# -- Step 4: Check model --
Write-Host "[4/5] Checking LLM model..." -ForegroundColor Yellow

# Read model name from config.yaml
$model = "qwen3:8b"
$configFile = Join-Path $root "config.yaml"
if (Test-Path $configFile) {
    $lines = Get-Content $configFile
    $modelLine = $lines | Where-Object { $_ -match '^\s*model:' }
    if ($modelLine) {
        $parts = $modelLine -split ':', 2
        if ($parts.Length -eq 2) {
            $model = $parts[1].Trim().Trim('"').Trim("'")
        }
    }
}

if ($ollamaRunning) {
    try {
        $tags = Invoke-RestMethod -Uri "http://localhost:11434/api/tags" -TimeoutSec 5
        $found = $tags.models | Where-Object { $_.name -like "$model*" }
        if ($found) {
            Write-Host "  OK  Model $model available" -ForegroundColor Green
        } else {
            Write-Host "  ...  Pulling model $model (this may take a while on first run)" -ForegroundColor DarkYellow
            ollama pull $model
            Write-Host "  OK  Model $model downloaded" -ForegroundColor Green
        }
    } catch {
        Write-Host "  WARN  Could not verify model" -ForegroundColor DarkYellow
    }
} else {
    Write-Host "  SKIP  Ollama not running, model check skipped" -ForegroundColor DarkYellow
}

# -- Step 5: Launch TUI --
Write-Host "[5/5] Launching TUI..." -ForegroundColor Yellow
Write-Host ""
Write-Host "  Starting interactive terminal... (Ctrl+C to exit)" -ForegroundColor Cyan
Write-Host "  -------------------------------------------------" -ForegroundColor DarkGray
Write-Host ""

python -m tui
