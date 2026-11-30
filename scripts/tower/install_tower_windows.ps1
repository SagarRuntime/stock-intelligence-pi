<#
 Windows 11 tower installer (Docker Desktop with WSL2 backend + NVIDIA driver).
 Run in an elevated PowerShell:
   .\install_tower_windows.ps1 -PiApiUrl http://raspberrypi.local:8000 -WorkerToken sip_xxx
 What it does: validates WSL2/Docker/NVIDIA GPU, writes .env.tower, starts the worker container and registers a
 Scheduled Task that launches it at boot (Docker Desktop must be set to "Start when you sign in" or run as a service).
#>
param(
  [Parameter(Mandatory = $true)][string]$PiApiUrl,
  [Parameter(Mandatory = $true)][string]$WorkerToken,
  [string]$WorkerName = $env:COMPUTERNAME
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

function Fail($m) { Write-Host "[FAIL] $m" -ForegroundColor Red; exit 1 }
function Ok($m)   { Write-Host "[ok]   $m" -ForegroundColor Green }

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrator')) { Fail 'Run PowerShell as Administrator.' }
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Fail 'Docker Desktop not found. Install it and enable the WSL2 backend.' }
docker info *> $null; if ($LASTEXITCODE -ne 0) { Fail 'Docker daemon not running. Start Docker Desktop.' }
Ok 'Docker running'

if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
  $gpu = nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader
  Ok "GPU: $gpu"
  docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi -L *> $null
  if ($LASTEXITCODE -eq 0) { Ok 'Docker can access the GPU' } else { Write-Host '[warn] Docker cannot see the GPU (update NVIDIA driver; enable WSL2 integration). Worker will run CPU-only.' -ForegroundColor Yellow }
} else { Write-Host '[warn] nvidia-smi not found - install the NVIDIA driver. Worker will run CPU-only.' -ForegroundColor Yellow }

try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 "$PiApiUrl/api/health" | Out-Null; Ok 'Raspberry Pi API reachable' }
catch { Write-Host '[warn] Pi API not reachable right now (fine if the Pi is on another network; the worker keeps retrying).' -ForegroundColor Yellow }

$envFile = Join-Path $root '.env.tower'
@("SIP_PI_API_URL=$PiApiUrl", "SIP_WORKER_API_TOKEN=$WorkerToken", "SIP_WORKER_NAME=$WorkerName") | Set-Content -Encoding ascii $envFile
icacls $envFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null   # token readable only by you

Push-Location $root
docker compose -f docker-compose.tower.yml --env-file .env.tower up -d --build
if ($LASTEXITCODE -ne 0) { Pop-Location; Fail 'docker compose failed' }
Pop-Location

$action  = New-ScheduledTaskAction -Execute 'docker' -Argument "compose -f `"$root\docker-compose.tower.yml`" --env-file `"$root\.env.tower`" up -d"
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 2)
Register-ScheduledTask -TaskName 'StockIntelligenceTower' -Action $action -Trigger $trigger -Settings $settings -RunLevel Highest -Force | Out-Null
Ok 'Scheduled task StockIntelligenceTower registered (starts the worker at boot)'
Write-Host "Update later with: git pull; docker compose -f docker-compose.tower.yml --env-file .env.tower up -d --build"
