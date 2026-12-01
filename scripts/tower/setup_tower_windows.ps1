<#
.SYNOPSIS
  Complete Windows setup for the Stock Intelligence Tower (analysis + dashboard).

.DESCRIPTION
  One-command Tower deploy for Windows 11 with Docker Desktop + WSL2 + NVIDIA GPU.
  Does everything: checks prerequisites, creates .env.tower, installs Ollama,
  pulls models, starts services, registers auto-start Scheduled Task.

.PARAMETER PiIp
  LAN IP address of the Raspberry Pi (e.g. 192.168.0.206).

.PARAMETER DbPassword
  PostgreSQL sip_app password (same as SIP_APP_PASSWORD in Pi's .env).

.PARAMETER WorkerToken
  Tower worker API token (create with: POST /api/auth/tokens on the Pi).

.PARAMETER DbUser
  PostgreSQL user for direct DB connection. Default: sip_app.

.PARAMETER DbName
  PostgreSQL database name. Default: stockintel.

.PARAMETER DbPort
  PostgreSQL port on the Pi. Default: 5432.

.PARAMETER OllamaModel
  Ollama LLM model to pull. Default: llama3.1:8b.

.PARAMETER EmbedModel
  Ollama embedding model to pull. Default: nomic-embed-text.

.PARAMETER WorkerName
  Name for this tower worker. Default: $env:COMPUTERNAME.

.PARAMETER SkipOllama
  Skip Ollama installation and model pull.

.PARAMETER SkipScheduledTask
  Skip registering the Windows Scheduled Task for auto-start.

.EXAMPLE
  .\scripts\tower\setup_tower_windows.ps1 -PiIp 192.168.0.206 -DbPassword MyPass -WorkerToken sip_xxx
#>
param(
    [Parameter(Mandatory = $true)][string]$PiIp,
    [Parameter(Mandatory = $true)][string]$DbPassword,
    [Parameter(Mandatory = $true)][string]$WorkerToken,
    [string]$DbUser       = "sip_app",
    [string]$DbName       = "stockintel",
    [int]   $DbPort       = 5432,
    [string]$OllamaModel  = "llama3.1:8b",
    [string]$EmbedModel   = "nomic-embed-text",
    [string]$WorkerName   = $env:COMPUTERNAME,
    [switch]$SkipOllama,
    [switch]$SkipScheduledTask
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

function Fail($m)  { Write-Host "[FAIL] $m" -ForegroundColor Red;    exit 1 }
function Ok($m)    { Write-Host "[ok]   $m" -ForegroundColor Green }
function Info($m)  { Write-Host "[info] $m" -ForegroundColor Cyan }
function Warn($m)  { Write-Host "[warn] $m" -ForegroundColor Yellow }
function Step($m)  { Write-Host "`n── $m" -ForegroundColor White }

# ── 1. Check prerequisites ────────────────────────────────────────────────────
Step "1. Checking prerequisites"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrator')) {
    Fail "Run PowerShell as Administrator."
}

# Docker Desktop
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker Desktop not found. Install from https://www.docker.com/products/docker-desktop/ and enable WSL2 backend."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) { Fail "Docker daemon not running. Start Docker Desktop." }
Ok "Docker Desktop running"

# WSL2
$wslVersion = wsl --status 2>&1 | Select-String "Default Version: 2"
if ($wslVersion) { Ok "WSL2 is the default backend" }
else { Warn "WSL2 may not be the default Docker backend — check Docker Desktop > Settings > General > Use WSL2" }

# ── 2. Check NVIDIA GPU ───────────────────────────────────────────────────────
Step "2. Checking NVIDIA GPU"

$hasGpu = $false
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $gpu = nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>&1
    if ($LASTEXITCODE -eq 0) {
        Ok "GPU: $gpu"
        $hasGpu = $true
        # Test Docker GPU access
        docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi -L *> $null
        if ($LASTEXITCODE -eq 0) { Ok "Docker can access the GPU" }
        else { Warn "Docker cannot see the GPU. Update NVIDIA driver and enable WSL2 GPU integration. Worker will run CPU-only." }
    }
} else {
    Warn "nvidia-smi not found. Install the NVIDIA driver from https://www.nvidia.com/drivers. Worker will run CPU-only."
}

# ── 3. Test Pi connectivity ───────────────────────────────────────────────────
Step "3. Testing Pi connectivity"

$piApiUrl = "http://${PiIp}:8000"
try {
    $resp = Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 "$piApiUrl/api/health" -ErrorAction Stop
    Ok "Pi API reachable at $piApiUrl"
} catch {
    Warn "Pi API not reachable at $piApiUrl (fine if Pi is on a different subnet; worker keeps retrying)."
}

# Test direct DB connection
Info "Testing direct PostgreSQL connection to Pi (${PiIp}:${DbPort})..."
$testConn = python3 -c "
import sys
try:
    import psycopg
    psycopg.connect(host='$PiIp', port=$DbPort, dbname='$DbName', user='$DbUser', password='$DbPassword', connect_timeout=5).close()
    print('ok')
except Exception as e:
    print(f'fail: {e}')
" 2>&1
if ($testConn -match "^ok") {
    Ok "Direct PostgreSQL connection to Pi succeeded"
} else {
    Warn "Direct PostgreSQL connection test: $testConn"
    Warn "Ensure scripts/pi/configure_pg_lan.sh has been run on the Pi."
}

# ── 4. Create .env.tower ──────────────────────────────────────────────────────
Step "4. Creating .env.tower"

$envFile = Join-Path $root ".env.tower"
$dbUrl   = "postgresql+psycopg://${DbUser}:${DbPassword}@${PiIp}:${DbPort}/${DbName}"
$envContent = @"
# Generated by setup_tower_windows.ps1 on $(Get-Date -Format 'yyyy-MM-dd HH:mm')
# NEVER commit this file — it contains secrets.

# ---- Pi connection -----------------------------------------------------------
SIP_PI_IP=$PiIp
SIP_PI_API_URL=$piApiUrl
SIP_WORKER_API_TOKEN=$WorkerToken

# ---- Pi database (direct connection for heavy reads/writes) ------------------
SIP_DB_USER=$DbUser
SIP_DB_PASSWORD=$DbPassword
SIP_DB_NAME=$DbName
SIP_DATABASE_URL=$dbUrl

# ---- Tower worker settings ---------------------------------------------------
SIP_WORKER_NAME=$WorkerName
SIP_WORKER_CONCURRENCY=4
SIP_LOG_LEVEL=INFO

# ---- Ollama ------------------------------------------------------------------
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=$OllamaModel
OLLAMA_EMBED_MODEL=$EmbedModel
"@

$envContent | Set-Content -Encoding ascii $envFile
# Restrict file permissions to current user only
icacls $envFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
Ok ".env.tower written to $envFile"

# ── 5. Install Ollama ─────────────────────────────────────────────────────────
Step "5. Installing Ollama"

if ($SkipOllama) {
    Info "Skipping Ollama installation (--SkipOllama)"
} else {
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Ok "Ollama already installed: $(ollama --version 2>&1)"
    } else {
        Info "Installing Ollama via winget..."
        $installed = $false
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) { $installed = $true; Ok "Ollama installed via winget" }
        }
        if (-not $installed) {
            Info "winget failed or not available — downloading Ollama installer directly..."
            $ollamaInstaller = Join-Path $env:TEMP "OllamaSetup.exe"
            Invoke-WebRequest -Uri "https://ollama.com/download/OllamaSetup.exe" -OutFile $ollamaInstaller -UseBasicParsing
            Start-Process -FilePath $ollamaInstaller -ArgumentList "/S" -Wait
            Ok "Ollama installed via direct download"
        }
    }

    # ── 6. Pull Ollama models ─────────────────────────────────────────────────
    Step "6. Pulling Ollama models"

    # Start Ollama service if not running
    $ollamaProc = Get-Process ollama -ErrorAction SilentlyContinue
    if (-not $ollamaProc) {
        Info "Starting Ollama service..."
        Start-Process ollama -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 5
    }

    foreach ($model in @($OllamaModel, $EmbedModel)) {
        Info "Pulling model: $model (this may take several minutes on first run)..."
        ollama pull $model
        if ($LASTEXITCODE -eq 0) { Ok "Model ready: $model" }
        else { Warn "Failed to pull $model — worker will use regex fallback for LLM jobs" }
    }
}

# ── 7. Build and start Tower services ─────────────────────────────────────────
Step "7. Starting Tower services (dashboard + worker)"

Push-Location $root
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d --build
if ($LASTEXITCODE -ne 0) { Pop-Location; Fail "docker compose failed — check output above" }
Pop-Location
Ok "Tower services started"

# ── 8. Register Windows Scheduled Task for auto-start ─────────────────────────
Step "8. Registering Windows Scheduled Task"

if ($SkipScheduledTask) {
    Info "Skipping Scheduled Task registration (--SkipScheduledTask)"
} else {
    $action   = New-ScheduledTaskAction -Execute 'docker' `
                    -Argument "compose -f `"$root\docker-compose.tower.yml`" --env-file `"$root\.env.tower`" up -d"
    $trigger  = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 5 `
                    -RestartInterval (New-TimeSpan -Minutes 2) -ExecutionTimeLimit (New-TimeSpan -Hours 0)
    Register-ScheduledTask -TaskName 'StockIntelligenceTower' -Action $action -Trigger $trigger `
        -Settings $settings -RunLevel Highest -Force | Out-Null
    Ok "Scheduled Task 'StockIntelligenceTower' registered (auto-starts at boot)"
}

# ── 9. Show status ────────────────────────────────────────────────────────────
Step "9. Status"

Start-Sleep -Seconds 5
Push-Location $root
docker compose -f docker-compose.tower.yml --env-file .env.tower ps
Pop-Location

Write-Host ""
Write-Host "╔══════════════════════════════════════════════════════════════════╗" -ForegroundColor Green
Write-Host "║  Tower setup complete!                                           ║" -ForegroundColor Green
Write-Host "╠══════════════════════════════════════════════════════════════════╣" -ForegroundColor Green
Write-Host "║  Dashboard:   http://localhost:8501                              ║" -ForegroundColor Green
Write-Host "║  Pi API:      $piApiUrl" -ForegroundColor Green
Write-Host "║  Pi DB:       ${PiIp}:${DbPort}/${DbName}                       ║" -ForegroundColor Green
Write-Host "╠══════════════════════════════════════════════════════════════════╣" -ForegroundColor Green
Write-Host "║  Update:  git pull && docker compose -f docker-compose.tower.yml ║" -ForegroundColor Cyan
Write-Host "║           --env-file .env.tower up -d --build                   ║" -ForegroundColor Cyan
Write-Host "║  Logs:    docker compose -f docker-compose.tower.yml logs -f    ║" -ForegroundColor Cyan
Write-Host "╚══════════════════════════════════════════════════════════════════╝" -ForegroundColor Green
