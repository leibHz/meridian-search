# Stop the processes started by tools\start_local.ps1 (logs\pids.json).
# Only PIDs recorded by the launcher are stopped - never unrelated listeners.

[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$PidsFile = Join-Path $Root "logs\pids.json"

if (-not (Test-Path $PidsFile)) {
    Write-Host "Nenhum pids.json encontrado - nada iniciado por tools\start_local.ps1."
    exit 0
}

$Data = Get-Content -Path $PidsFile -Raw | ConvertFrom-Json
$Stopped = @()

foreach ($Name in @("app", "webhook")) {
    $Id = $Data.$Name
    if (-not $Id) { continue }
    $Process = Get-Process -Id $Id -ErrorAction SilentlyContinue
    if (-not $Process) {
        Write-Host "$Name (PID $Id) ja nao esta rodando."
        continue
    }
    try {
        # Kill the whole tree: the venv python.exe launcher keeps a child
        # interpreter, and that child is the one holding the port.
        & taskkill.exe /PID $Id /T /F *> $null
        $Stopped += "$Name (PID $Id)"
        Write-Host "Parado: $Name (PID $Id)"
    } catch {
        Write-Host "Falha ao parar $Name (PID $Id): $($_.Exception.Message)" -ForegroundColor Red
    }
}

if ($Stopped.Count -gt 0) {
    Start-Sleep -Milliseconds 500
}

Remove-Item -Path $PidsFile -Force -ErrorAction SilentlyContinue
Write-Host "Pronto."
