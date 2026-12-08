param([int]$Port = 8765)
$ErrorActionPreference = 'Stop'
$address = "http://127.0.0.1:$Port"
$health = try { Invoke-RestMethod "$address/health" -TimeoutSec 2 } catch { $null }
if (-not $health -or $health.service -ne 'garden-local') {
    Write-Output "Garden is not running on $address."
    exit 0
}
$headers = @{ Origin = $address }
if ($health.owner_access) {
    $file = Join-Path $PSScriptRoot "data/local_mvp/control-$Port.token"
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
for ($i = 0; $i -lt 20; $i++) {
    $running = try { Invoke-RestMethod "$address/health" -TimeoutSec 1 } catch { $null }
    if (-not $running -or $running.pid -ne $health.pid) {
        Write-Output "Garden stopped."
        exit 0
    }
    Start-Sleep -Milliseconds 250
}
throw "Garden did not stop within the wait window."
