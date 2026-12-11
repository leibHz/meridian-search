# Meridian Search - start app + webhook receiver with separated logs.
#
#   powershell -ExecutionPolicy Bypass -File tools\start_local.ps1
#
# Logs:
#   logs\app\app.log              rotating application/server log
#   logs\app\console.out.log      raw stdout of the app process
#   logs\app\console.err.log      raw stderr of the app process
#   logs\webhook\webhook-*.log    timestamped webhook payload log
#   logs\webhook\console.out.log  raw stdout of the receiver
#   logs\webhook\console.err.log  raw stderr of the receiver

[CmdletBinding()]
param(
    [int]$AppPort = 5000,
    [int]$WebhookPort = 5001
)

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    Write-Host "ERRO: Python do virtualenv nao encontrado em $Python" -ForegroundColor Red
    Write-Host "Ative/crie o .venv antes de iniciar (ver README)."
    exit 1
}

$AppLogDir = Join-Path $Root "logs\app"
$WebhookLogDir = Join-Path $Root "logs\webhook"
New-Item -ItemType Directory -Force -Path $AppLogDir, $WebhookLogDir | Out-Null

function Test-PortBusy {
    param([int]$Port)
    try {
        $listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction Stop
        return [bool]$listener
    } catch {
        return $false
    }
}

function Wait-Endpoint {
    param([string]$Url, [int]$TimeoutSeconds = 15)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                return $true
            }
        } catch {
            # not ready yet
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

Write-Host "Meridian Search - iniciando processos locais" -ForegroundColor Cyan
Write-Host "Raiz: $Root"

# ---------- webhook receiver ----------
$WebhookProcess = $null
if (Test-PortBusy $WebhookPort) {
    Write-Host "Webhook: porta $WebhookPort ja em uso - mantendo o processo existente."
} else {
    $WebhookArgs = @(
        "-u",
        "tools\webhook_receiver.py",
        "--port", "$WebhookPort",
        "--log-dir", "logs\webhook"
    )
    $WebhookProcess = Start-Process -FilePath $Python -ArgumentList $WebhookArgs `
        -WorkingDirectory $Root `
        -RedirectStandardOutput (Join-Path $WebhookLogDir "console.out.log") `
        -RedirectStandardError (Join-Path $WebhookLogDir "console.err.log") `
        -WindowStyle Hidden -PassThru
    Write-Host "Webhook: iniciado (PID $($WebhookProcess.Id)) em http://127.0.0.1:$WebhookPort/webhook"
}

# ---------- app ----------
$AppProcess = $null
if (Test-PortBusy $AppPort) {
    Write-Host "App: porta $AppPort ja em uso - mantendo o processo existente."
} else {
    $env:PORT = "$AppPort"
    $env:HOST = "127.0.0.1"
    $env:MERIDIAN_LOG_DIR = "logs\app"
    $AppProcess = Start-Process -FilePath $Python -ArgumentList @("-u", "wsgi.py") `
        -WorkingDirectory $Root `
        -RedirectStandardOutput (Join-Path $AppLogDir "console.out.log") `
        -RedirectStandardError (Join-Path $AppLogDir "console.err.log") `
        -WindowStyle Hidden -PassThru
    Write-Host "App: iniciado (PID $($AppProcess.Id)) em http://127.0.0.1:$AppPort"
}

Start-Sleep -Seconds 2

# ---------- health checks ----------
$AppOk = Wait-Endpoint "http://127.0.0.1:$AppPort/"
$WebhookOk = Wait-Endpoint "http://127.0.0.1:$WebhookPort/health"

Write-Host ""
if ($AppOk) {
    Write-Host "OK  app      http://127.0.0.1:$AppPort" -ForegroundColor Green
} else {
    Write-Host "FALHOU app   http://127.0.0.1:$AppPort" -ForegroundColor Red
    if ($AppProcess -and $AppProcess.HasExited) {
        Write-Host "     o processo terminou (exit code $($AppProcess.ExitCode)). Ultimas linhas:"
        Get-Content (Join-Path $AppLogDir "console.err.log") -Tail 20 -ErrorAction SilentlyContinue
    }
}
if ($WebhookOk) {
    Write-Host "OK  webhook  http://127.0.0.1:$WebhookPort/webhook" -ForegroundColor Green
} else {
    Write-Host "FALHOU webhook http://127.0.0.1:$WebhookPort/webhook" -ForegroundColor Red
    if ($WebhookProcess -and $WebhookProcess.HasExited) {
        Write-Host "     o processo terminou (exit code $($WebhookProcess.ExitCode)). Ultimas linhas:"
        Get-Content (Join-Path $WebhookLogDir "console.err.log") -Tail 20 -ErrorAction SilentlyContinue
    }
}

$Pids = [ordered]@{
    started_at = (Get-Date).ToString("o")
    app        = if ($AppProcess) { $AppProcess.Id } else { $null }
    webhook    = if ($WebhookProcess) { $WebhookProcess.Id } else { $null }
}
$Pids | ConvertTo-Json | Set-Content -Path (Join-Path $Root "logs\pids.json") -Encoding UTF8

Write-Host ""
Write-Host "Logs:"
Write-Host "  app      -> logs\app\app.log        (console: logs\app\console.*.log)"
Write-Host "  webhook  -> logs\webhook\webhook-*.log (console: logs\webhook\console.*.log)"
Write-Host ""
Write-Host "Para parar: powershell -ExecutionPolicy Bypass -File tools\stop_local.ps1"

if (-not $AppOk) { exit 1 }
