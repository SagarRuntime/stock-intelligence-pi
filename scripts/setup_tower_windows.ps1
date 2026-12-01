param(
    [string]$PiIp = "",
    [string]$DbPassword = "",
    [string]$WorkerToken = ""
)
$ErrorActionPreference = "Stop"
function Write-Ok($m)   { Write-Host "[OK]   $m" -ForegroundColor Green }
function Write-Info($m) { Write-Host "[..]   $m" -ForegroundColor Cyan }
function Write-Warn($m) { Write-Host "[WARN] $m" -ForegroundColor Yellow }
function Write-Fail($m) { Write-Host "[FAIL] $m" -ForegroundColor Red; exit 1 }

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Stock Intelligence Pi - Tower Setup" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Check Docker
Write-Info "Checking Docker Desktop..."
$dockerOut = docker info 2>&1
if ($LASTEXITCODE -ne 0) { Write-Fail "Docker Desktop not running. Start it first." }
Write-Ok "Docker running"

# 2. Check GPU
Write-Info "Checking NVIDIA GPU..."
$gpuOut = nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>&1
if ($LASTEXITCODE -eq 0) { Write-Ok "GPU: $gpuOut" } else { Write-Warn "No GPU found - CPU only mode" }

# 3. Repo location
$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Write-Info "Repo: $RepoRoot"
Set-Location $RepoRoot

# 4. Get Pi details
Write-Host ""
Write-Host "Enter Pi connection details:" -ForegroundColor Yellow
if (-not $PiIp)       { $PiIp       = Read-Host "  Pi IP address (e.g. 192.168.0.206)" }
if (-not $DbPassword) { $DbPassword = Read-Host "  Pi DB password (SIP_APP_PASSWORD from Pi .env)" }
if (-not $WorkerToken) {
    Write-Host "  Worker token: run on Pi to get one:" -ForegroundColor Gray
    Write-Host "    ./scripts/pi/get_worker_token.sh" -ForegroundColor Gray
    $WorkerToken = Read-Host "  Worker token (sip_xxx) or press Enter to skip"
}

# 5. Test Pi
Write-Info "Testing Pi connection..."
try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "http://${PiIp}:8000/api/health" -TimeoutSec 5
    Write-Ok "Pi API reachable"
} catch {
    Write-Warn "Pi not reachable yet - continuing anyway"
}

# 6. Create .env.tower (no here-string, build line by line)
Write-Info "Creating .env.tower..."
$lines = @(
    "SIP_PI_IP=$PiIp",
    "SIP_API_BASE_URL=http://${PiIp}:8000",
    "SIP_WORKER_API_TOKEN=$WorkerToken",
    "SIP_DATABASE_URL=postgresql+psycopg://sip_app:${DbPassword}@${PiIp}:5432/stockintel",
    "SIP_WORKER_CONCURRENCY=4",
    "SIP_WORKER_QUEUE=tower",
    "SIP_LOCAL_ACCESS=true",
    "SIP_ENV=production",
    "SIP_LOG_LEVEL=INFO",
    "OLLAMA_BASE_URL=http://host.docker.internal:11434",
    "OLLAMA_MODEL=llama3.1:8b",
    "OLLAMA_EMBED_MODEL=nomic-embed-text"
)
[System.IO.File]::WriteAllLines("$RepoRoot\.env.tower", $lines, [System.Text.Encoding]::ASCII)
Write-Ok ".env.tower created"

# 7. Install Ollama
Write-Info "Checking Ollama..."
$ollamaOk = $false
try {
    $null = ollama --version 2>&1
    Write-Ok "Ollama already installed"
    $ollamaOk = $true
} catch {
    Write-Info "Installing Ollama via winget..."
    winget install Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "Ollama installed"
        $ollamaOk = $true
    } else {
        Write-Warn "winget failed. Download from https://ollama.com/download/windows then re-run."
    }
}

# 8. Pull models
if ($ollamaOk) {
    Write-Info "Pulling llama3.1:8b (4.7GB - takes 10-20 min)..."
    ollama pull llama3.1:8b
    Write-Info "Pulling nomic-embed-text (274MB)..."
    ollama pull nomic-embed-text
    Write-Ok "Models ready"
}

# 9. Build and start
Write-Info "Building Tower Docker images..."
docker compose -f docker-compose.tower.yml --env-file .env.tower build
if ($LASTEXITCODE -ne 0) { Write-Fail "Build failed. Check: docker compose -f docker-compose.tower.yml logs" }

Write-Info "Starting Tower services..."
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d
if ($LASTEXITCODE -ne 0) { Write-Fail "Start failed." }

# 10. Wait for dashboard
Write-Info "Waiting for dashboard..."
$ready = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep 3
    try {
        $null = Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8501/_stcore/health" -TimeoutSec 2
        $ready = $true
        break
    } catch {}
}
if ($ready) { Write-Ok "Dashboard ready at http://localhost:8501" } else { Write-Warn "Dashboard slow to start - check logs" }

# 11. Scheduled Task
Write-Info "Registering auto-start task..."
try {
    $dcArgs = "compose -f `"$RepoRoot\docker-compose.tower.yml`" --env-file `"$RepoRoot\.env.tower`" up -d"
    $action = New-ScheduledTaskAction -Execute "docker" -Argument $dcArgs
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2)
    Register-ScheduledTask -TaskName "StockIntelligenceTower" -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest -Force | Out-Null
    Write-Ok "Auto-start task registered"
} catch {
    Write-Warn "Could not register task: $_"
}

# 12. Done
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Tower setup complete!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Dashboard : http://localhost:8501" -ForegroundColor Cyan
Write-Host "  Pi API    : http://${PiIp}:8000/api/health" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Commands:" -ForegroundColor White
Write-Host "    docker compose -f docker-compose.tower.yml logs -f"
Write-Host "    docker compose -f docker-compose.tower.yml ps"
Write-Host "    docker compose -f docker-compose.tower.yml down"
Write-Host ""
if ($ready) { Start-Process "http://localhost:8501" }
