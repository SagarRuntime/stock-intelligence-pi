# ============================================================
# Stock Intelligence Pi - Tower PC Setup (Windows)
# ============================================================
# Run in PowerShell as Administrator:
#   cd F:\work\wchat\stock\stock-intelligence-pi
#   .\scripts\setup_tower_windows.ps1
#
# Parameters (optional - script will prompt if not provided):
#   -PiIp        Pi's LAN IP (e.g. 192.168.0.206)
#   -DbPassword  SIP_APP_PASSWORD from Pi's .env
#   -WorkerToken sip_xxx token from Pi API
# ============================================================

param(
    [string]$PiIp        = "",
    [string]$DbPassword  = "",
    [string]$WorkerToken = "",
    [string]$InstallDir  = "C:\stock-intelligence-pi"
)

$ErrorActionPreference = "Stop"

function Write-Ok($msg)   { Write-Host "[OK]   $msg" -ForegroundColor Green }
function Write-Info($msg) { Write-Host "[..]   $msg" -ForegroundColor Cyan }
function Write-Warn($msg) { Write-Host "[WARN] $msg" -ForegroundColor Yellow }
function Write-Fail($msg) { Write-Host "[FAIL] $msg" -ForegroundColor Red; exit 1 }

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Stock Intelligence Pi - Tower Setup" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

# ------------------------------------------------------------------
# 1. Check Docker Desktop
# ------------------------------------------------------------------
Write-Info "Checking Docker Desktop..."
try {
    $null = docker info 2>&1
    Write-Ok "Docker is running"
} catch {
    Write-Fail "Docker Desktop is not running. Start Docker Desktop first, then re-run this script."
}

# ------------------------------------------------------------------
# 2. Check NVIDIA GPU
# ------------------------------------------------------------------
Write-Info "Checking NVIDIA GPU..."
$hasGpu = $false
try {
    $gpuInfo = nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "GPU found: $gpuInfo"
        $hasGpu = $true
    }
} catch {
    Write-Warn "nvidia-smi not found - tower worker will run CPU-only (no GPU acceleration)"
}

# ------------------------------------------------------------------
# 3. Get repo (already cloned - just update)
# ------------------------------------------------------------------
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot  = Split-Path -Parent $ScriptDir

Write-Info "Using repo at: $RepoRoot"
Set-Location $RepoRoot

# ------------------------------------------------------------------
# 4. Collect Pi connection details
# ------------------------------------------------------------------
Write-Host ""
Write-Host "Pi Connection Details" -ForegroundColor Yellow
Write-Host "---------------------" -ForegroundColor Yellow

if (-not $PiIp) {
    $PiIp = Read-Host "  Pi IP address (e.g. 192.168.0.206)"
}
if (-not $PiIp) { Write-Fail "Pi IP is required" }

if (-not $DbPassword) {
    Write-Host "  DB password = SIP_APP_PASSWORD from Pi's .env file"
    $DbPassword = Read-Host "  Pi database password (SIP_APP_PASSWORD)"
}
if (-not $DbPassword) { Write-Fail "Database password is required" }

if (-not $WorkerToken) {
    Write-Host ""
    Write-Host "  To get a worker token, run on the Pi:" -ForegroundColor Gray
    Write-Host "    ADMIN_PW=`$(grep '^SIP_ADMIN_PASSWORD=' .env | cut -d= -f2)" -ForegroundColor Gray
    Write-Host "    TOKEN=`$(curl -s -X POST http://localhost:8000/api/auth/login -H 'Content-Type: application/json' -d `"{`"username`":`"admin`",`"password`":`"`$ADMIN_PW`"`}" | python3 -c `"import sys,json; print(json.load(sys.stdin)['token'])`")" -ForegroundColor Gray
    Write-Host "    curl -s -X POST `"http://localhost:8000/api/auth/tokens?name=tower`" -H `"Authorization: Bearer `$TOKEN`"" -ForegroundColor Gray
    Write-Host ""
    $WorkerToken = Read-Host "  Worker token (sip_xxx) - press Enter to skip for now"
}

# ------------------------------------------------------------------
# 5. Test Pi connectivity
# ------------------------------------------------------------------
Write-Info "Testing connection to Pi at $PiIp..."
try {
    $health = Invoke-WebRequest -UseBasicParsing -Uri "http://${PiIp}:8000/api/health" -TimeoutSec 5
    Write-Ok "Pi API reachable: $($health.Content)"
} catch {
    Write-Warn "Pi API not reachable right now (Pi may still be setting up). Continuing anyway."
}

# ------------------------------------------------------------------
# 6. Create .env.tower
# ------------------------------------------------------------------
Write-Info "Creating .env.tower..."

$envContent = @"
# Stock Intelligence Pi - Tower PC environment
# Pi connection
SIP_PI_IP=$PiIp
SIP_API_BASE_URL=http://${PiIp}:8000
SIP_WORKER_API_TOKEN=$WorkerToken

# Direct DB connection to Pi's PostgreSQL
SIP_DATABASE_URL=postgresql+psycopg://sip_app:${DbPassword}@${PiIp}:5432/stockintel

# Tower worker settings
SIP_WORKER_CONCURRENCY=4
SIP_WORKER_QUEUE=tower
SIP_LOCAL_ACCESS=true
SIP_ENV=production
SIP_LOG_LEVEL=INFO

# Ollama (runs on Tower host)
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=llama3.1:8b
OLLAMA_EMBED_MODEL=nomic-embed-text
"@

$envContent | Out-File -FilePath ".env.tower" -Encoding ascii
icacls ".env.tower" /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
Write-Ok ".env.tower created"

# ------------------------------------------------------------------
# 7. Install Ollama
# ------------------------------------------------------------------
Write-Info "Checking Ollama..."
$ollamaInstalled = $false
try {
    $null = ollama --version 2>&1
    Write-Ok "Ollama already installed"
    $ollamaInstalled = $true
} catch {
    Write-Info "Installing Ollama..."
    try {
        winget install Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements
        Write-Ok "Ollama installed via winget"
        $ollamaInstalled = $true
    } catch {
        Write-Warn "winget install failed. Download Ollama manually from: https://ollama.com/download/windows"
        Write-Warn "After installing, re-run this script or run: ollama pull llama3.1:8b"
    }
}

# ------------------------------------------------------------------
# 8. Pull Ollama models
# ------------------------------------------------------------------
if ($ollamaInstalled) {
    Write-Info "Pulling Ollama models (this takes 10-20 minutes on first run)..."
    Write-Info "Pulling llama3.1:8b (4.7GB)..."
    ollama pull llama3.1:8b
    Write-Info "Pulling nomic-embed-text (274MB)..."
    ollama pull nomic-embed-text
    Write-Ok "Ollama models ready"
} else {
    Write-Warn "Skipping model pull - install Ollama first then run: ollama pull llama3.1:8b && ollama pull nomic-embed-text"
}

# ------------------------------------------------------------------
# 9. Build and start Tower services
# ------------------------------------------------------------------
Write-Info "Building Tower Docker images..."
docker compose -f docker-compose.tower.yml --env-file .env.tower build
if ($LASTEXITCODE -ne 0) { Write-Fail "Docker build failed" }

Write-Info "Starting Tower services..."
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d
if ($LASTEXITCODE -ne 0) { Write-Fail "Docker compose up failed" }

# ------------------------------------------------------------------
# 10. Wait for dashboard
# ------------------------------------------------------------------
Write-Info "Waiting for dashboard to start..."
$ready = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep 3
    try {
        $null = Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8501/_stcore/health" -TimeoutSec 3
        $ready = $true
        break
    } catch {}
}
if ($ready) { Write-Ok "Dashboard is ready" } else { Write-Warn "Dashboard not responding yet - check: docker compose -f docker-compose.tower.yml logs dashboard" }

# ------------------------------------------------------------------
# 11. Register Windows Scheduled Task (auto-start on boot)
# ------------------------------------------------------------------
Write-Info "Registering auto-start Scheduled Task..."
try {
    $action   = New-ScheduledTaskAction -Execute "docker" -Argument "compose -f `"$RepoRoot\docker-compose.tower.yml`" --env-file `"$RepoRoot\.env.tower`" up -d"
    $trigger  = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2)
    Register-ScheduledTask -TaskName "StockIntelligenceTower" -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest -Force | Out-Null
    Write-Ok "Scheduled Task registered (auto-starts on boot)"
} catch {
    Write-Warn "Could not register Scheduled Task: $_"
}

# ------------------------------------------------------------------
# 12. Done
# ------------------------------------------------------------------
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Tower setup complete!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Dashboard : http://localhost:8501" -ForegroundColor Cyan
Write-Host "  Pi API    : http://${PiIp}:8000/api/health" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Useful commands:" -ForegroundColor White
Write-Host "    docker compose -f docker-compose.tower.yml logs -f"
Write-Host "    docker compose -f docker-compose.tower.yml ps"
Write-Host "    docker compose -f docker-compose.tower.yml down"
Write-Host "    docker compose -f docker-compose.tower.yml up -d"
Write-Host ""

if ($ready) {
    Start-Process "http://localhost:8501"
}
