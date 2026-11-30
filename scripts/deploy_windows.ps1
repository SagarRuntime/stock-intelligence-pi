# ============================================================
# Stock Intelligence Pi - Windows Setup & Deploy Script
# ============================================================
# Prerequisites:
#   - Docker Desktop (WSL2 backend): https://www.docker.com/products/docker-desktop/
#   - Git for Windows: https://git-scm.com/download/win
#   - Python 3.11+: https://www.python.org/downloads/
#
# Usage:
#   1. Open PowerShell (no admin needed except optional firewall step)
#   2. Run: .\scripts\deploy_windows.ps1
# ============================================================

param(
    [string]$DataDir   = "$env:USERPROFILE\stockdata",
    [string]$BindAddr  = "127.0.0.1",
    [switch]$LanAccess                    # pass -LanAccess to bind on all interfaces
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Ok($m)   { Write-Host "[ok]   $m" -ForegroundColor Green }
function Info($m) { Write-Host "[..]   $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "[warn] $m" -ForegroundColor Yellow }
function Fail($m) { Write-Host "[FAIL] $m" -ForegroundColor Red; exit 1 }

Set-Location $RepoRoot

# ------------------------------------------------------------------
# 1. Prerequisites
# ------------------------------------------------------------------
Info "Checking prerequisites..."
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker Desktop not found. Install from https://www.docker.com/products/docker-desktop/ then re-run."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) { Fail "Docker Desktop is not running. Start it and re-run." }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "Git not found. Install from https://git-scm.com/download/win"
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Fail "Python not found. Install from https://www.python.org/downloads/"
}
Ok "Docker, Git and Python found"

# ------------------------------------------------------------------
# 2. Data directories
# ------------------------------------------------------------------
Info "Creating data directories at $DataDir ..."
@("postgres","documents","market-data","backups\daily","backups\weekly","logs","export","cache") | ForEach-Object {
    New-Item -ItemType Directory -Force -Path "$DataDir\$_" | Out-Null
}
Ok "Data directories ready"

# ------------------------------------------------------------------
# 3. .env file
# ------------------------------------------------------------------
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    $safeData = $DataDir -replace '\\','/'
    if ($LanAccess) { $BindAddr = "0.0.0.0" }
    (Get-Content ".env") `
        -replace "SIP_HOST_DATA_ROOT=.*",         "SIP_HOST_DATA_ROOT=$safeData" `
        -replace "SIP_BIND_ADDR=.*",              "SIP_BIND_ADDR=$BindAddr" `
        -replace "SIP_PI_RAM_PROFILE=.*",         "SIP_PI_RAM_PROFILE=8gb" `
        -replace "SIP_PROVIDER=.*",               "SIP_PROVIDER=demo" `
        -replace "SIP_REQUIRE_STORAGE_MARKER=.*", "SIP_REQUIRE_STORAGE_MARKER=false" |
    Set-Content ".env"
    Ok ".env created"
} else {
    Ok ".env already exists - skipping (delete it to regenerate)"
}

# ------------------------------------------------------------------
# 4. Generate secrets
# ------------------------------------------------------------------
Info "Generating secrets..."
python - @"
import re, secrets
p = '.env'; out = []; generated = {}
for line in open(p):
    m = re.match(r'^([A-Z_]+)=CHANGE_ME(\s*#.*)?$', line.rstrip('\n'))
    if m:
        val = secrets.token_urlsafe(32)[:32]
        generated[m.group(1)] = val
        line = f'{m.group(1)}={val}{m.group(2) or ""}\n'
    out.append(line)
open(p, 'w').write(''.join(out))
if generated:
    print('  Generated: ' + ', '.join(generated.keys()))
"@
Ok "Secrets ready"

$adminPw = ((Get-Content ".env") | Select-String "^SIP_ADMIN_PASSWORD=").ToString().Split("=",2)[1] -replace "\s*#.*",""
Write-Host ""
Write-Host "  *** Admin password: $adminPw ***" -ForegroundColor Yellow
Write-Host "  (saved in .env - keep this file private)" -ForegroundColor Yellow
Write-Host ""

# ------------------------------------------------------------------
# 5. Build images
# ------------------------------------------------------------------
Info "Building Docker images (first run takes 3-5 minutes)..."
docker compose -f docker-compose.pi.yml --env-file .env build
if ($LASTEXITCODE -ne 0) { Fail "Docker build failed. Run: docker compose -f docker-compose.pi.yml logs" }
Ok "Images built"

# ------------------------------------------------------------------
# 6. Start PostgreSQL and wait
# ------------------------------------------------------------------
Info "Starting PostgreSQL..."
docker compose -f docker-compose.pi.yml --env-file .env up -d postgres
$tries = 0
do {
    Start-Sleep 3; $tries++
    $pgId = docker compose -f docker-compose.pi.yml --env-file .env ps -q postgres 2>$null
    $health = docker inspect --format='{{.State.Health.Status}}' $pgId 2>$null
} while ($health -ne "healthy" -and $tries -lt 30)
if ($health -ne "healthy") { Fail "PostgreSQL did not become healthy after 90s. Check: docker compose -f docker-compose.pi.yml logs postgres" }
Ok "PostgreSQL healthy"

# ------------------------------------------------------------------
# 7. Run migrations
# ------------------------------------------------------------------
Info "Running database migrations..."
docker compose -f docker-compose.pi.yml --env-file .env run --rm migrate
if ($LASTEXITCODE -ne 0) { Fail "Migrations failed" }
Ok "Migrations applied"

# ------------------------------------------------------------------
# 8. Start all services
# ------------------------------------------------------------------
Info "Starting backend, dashboard and worker..."
docker compose -f docker-compose.pi.yml --env-file .env up -d backend dashboard pi-worker

Info "Waiting for backend to be ready..."
$tries = 0; $ok = $false
do {
    Start-Sleep 3; $tries++
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "http://127.0.0.1:8000/api/health" -ErrorAction Stop
        $ok = ($r.StatusCode -eq 200)
    } catch { $ok = $false }
} while (-not $ok -and $tries -lt 20)
if ($ok) { Ok "Backend healthy" } else { Warn "Backend not responding yet. Check: docker compose -f docker-compose.pi.yml logs backend" }

# ------------------------------------------------------------------
# 9. Optional: LAN firewall rules
# ------------------------------------------------------------------
if ($LanAccess) {
    $ans = Read-Host "Open Windows Firewall for LAN access on ports 8000/8501? (requires admin) [y/N]"
    if ($ans -eq "y") {
        Start-Process powershell -Verb RunAs -Wait -ArgumentList @(
            "-Command",
            "New-NetFirewallRule -DisplayName 'StockIntelPi-API' -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -ErrorAction SilentlyContinue;" +
            "New-NetFirewallRule -DisplayName 'StockIntelPi-Dashboard' -Direction Inbound -Protocol TCP -LocalPort 8501 -Action Allow -ErrorAction SilentlyContinue;" +
            "Write-Host 'Firewall rules added'"
        )
    }
}

# ------------------------------------------------------------------
# 10. Done
# ------------------------------------------------------------------
$lanIp = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notmatch "Loopback|vEthernet" } | Select-Object -First 1).IPAddress
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Stock Intelligence Pi is running!" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Dashboard  : http://127.0.0.1:8501" -ForegroundColor Cyan
if ($LanAccess) { Write-Host "  LAN access : http://${lanIp}:8501" -ForegroundColor Cyan }
Write-Host "  API health : http://127.0.0.1:8000/api/health" -ForegroundColor Cyan
Write-Host "  Username   : admin" -ForegroundColor Cyan
Write-Host "  Password   : $adminPw" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Useful commands:" -ForegroundColor White
Write-Host "    docker compose -f docker-compose.pi.yml logs -f        # live logs"
Write-Host "    docker compose -f docker-compose.pi.yml ps             # service status"
Write-Host "    docker compose -f docker-compose.pi.yml down           # stop all"
Write-Host "    docker compose -f docker-compose.pi.yml up -d          # restart all"
Write-Host "    docker compose -f docker-compose.pi.yml restart pi-worker  # restart worker"
Write-Host ""
Start-Process "http://127.0.0.1:8501"
