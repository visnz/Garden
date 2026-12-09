param(
    [int]$Port = 8765,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$address = "http://127.0.0.1:$Port"
$data = Join-Path $root 'data/local_mvp'
$venv = Join-Path $root '.venv/Scripts/python.exe'
$python = if (Test-Path -LiteralPath $venv) { $venv } else { (Get-Command python -ErrorAction Stop).Source }
function Read-GardenHealth {
    try { Invoke-RestMethod "$address/health" -TimeoutSec 1 -ErrorAction Stop } catch { $null }
}
$health = Read-GardenHealth
if (-not $health -or $health.service -ne 'garden-local') {
    New-Item -Path $data -ItemType Directory -Force | Out-Null
    $options = @{
        FilePath = $python
        ArgumentList = @('-m','garden_web','--port',"$Port")
        WorkingDirectory = $root
        WindowStyle = 'Hidden'
        PassThru = $true
        RedirectStandardOutput = (Join-Path $data 'service.stdout.log')
        RedirectStandardError = (Join-Path $data 'service.stderr.log')
    }
    $child = Start-Process @options
    # Loading existing saves can take a while; wait up to 30 seconds for health.
    for ($i = 0; $i -lt 120; $i++) {
        $health = Read-GardenHealth
        if ($health -and $health.service -eq 'garden-local' -and $health.pid -eq $child.Id) { break }
        if ($child.HasExited) { break }
        Start-Sleep -Milliseconds 250
    }
    if (-not $health -or $health.service -ne 'garden-local' -or $health.pid -ne $child.Id) {
        throw "Garden did not start. See data/local_mvp/service.stderr.log"
    }
}
Write-Output "Garden ready $address/"
if (-not $NoBrowser) { Start-Process $address }
