param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
$address = "http://127.0.0.1:$Port"
$health = try { Invoke-RestMethod "$address/health" -TimeoutSec 2 } catch { $null }
if (-not $health -or $health.service -ne 'garden-local') {
    Write-Output "Garden is not running on $address."
    return
}
$gardenProcess = Get-Process -Id $health.pid -ErrorAction Stop
$headers = @{ Origin = $address }
if ($health.owner_access) {
    $root = Split-Path -Parent $PSScriptRoot
    $file = Join-Path $root "data/local_mvp/control-$Port.token"
    $headers['X-Garden-Control'] = (Get-Content -LiteralPath $file -Raw).Trim()
} else {
    $init = Invoke-RestMethod "$address/api/init" -TimeoutSec 3
    $headers['X-Garden-Token'] = $init.token
}
$params = @{
    Uri = "$address/api/shutdown"
    Method = 'Post'
    TimeoutSec = 5
    ContentType = 'application/json'
    Headers = $headers
    Body = '{}'
}
Invoke-RestMethod @params | Out-Null
if (-not $gardenProcess.HasExited) {
    Wait-Process -InputObject $gardenProcess -Timeout 180 -ErrorAction Stop
}
Write-Output "Garden stopped."
