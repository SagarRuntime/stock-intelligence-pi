<#
.SYNOPSIS
  One-command Tower deploy for Windows.

.DESCRIPTION
  Thin wrapper around setup_tower_windows.ps1.
  Usage: .\scripts\deploy_tower_windows.ps1 -PiIp 192.168.0.206 -DbPassword xxx -WorkerToken sip_xxx

.PARAMETER PiIp
  LAN IP address of the Raspberry Pi (e.g. 192.168.0.206).

.PARAMETER DbPassword
  PostgreSQL sip_app password (same as SIP_APP_PASSWORD in Pi's .env).

.PARAMETER WorkerToken
  Tower worker API token (create with: POST /api/auth/tokens on the Pi).

.PARAMETER DbUser
  PostgreSQL user. Default: sip_app.

.PARAMETER DbName
  PostgreSQL database name. Default: stockintel.

.PARAMETER DbPort
  PostgreSQL port on the Pi. Default: 5432.

.PARAMETER OllamaModel
  Ollama LLM model. Default: llama3.1:8b.

.PARAMETER EmbedModel
  Ollama embedding model. Default: nomic-embed-text.

.PARAMETER SkipOllama
  Skip Ollama installation and model pull.

.PARAMETER SkipScheduledTask
  Skip registering the Windows Scheduled Task.

.EXAMPLE
  .\scripts\deploy_tower_windows.ps1 -PiIp 192.168.0.206 -DbPassword MyPass -WorkerToken sip_xxx
#>
param(
    [Parameter(Mandatory = $true)][string]$PiIp,
    [Parameter(Mandatory = $true)][string]$DbPassword,
    [Parameter(Mandatory = $true)][string]$WorkerToken,
    [string]$DbUser      = "sip_app",
    [string]$DbName      = "stockintel",
    [int]   $DbPort      = 5432,
    [string]$OllamaModel = "llama3.1:8b",
    [string]$EmbedModel  = "nomic-embed-text",
    [switch]$SkipOllama,
    [switch]$SkipScheduledTask
)

$ErrorActionPreference = 'Stop'
$setupScript = Join-Path $PSScriptRoot "tower\setup_tower_windows.ps1"

if (-not (Test-Path $setupScript)) {
    Write-Host "[FAIL] Setup script not found: $setupScript" -ForegroundColor Red
    exit 1
}

$params = @{
    PiIp              = $PiIp
    DbPassword        = $DbPassword
    WorkerToken       = $WorkerToken
    DbUser            = $DbUser
    DbName            = $DbName
    DbPort            = $DbPort
    OllamaModel       = $OllamaModel
    EmbedModel        = $EmbedModel
}
if ($SkipOllama)        { $params['SkipOllama']        = $true }
if ($SkipScheduledTask) { $params['SkipScheduledTask'] = $true }

& $setupScript @params
