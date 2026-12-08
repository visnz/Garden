param(
    [ValidateRange(1, 65535)][int]$Port = 8765,
    [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'Stop-Garden.ps1') -Port $Port
& (Join-Path $PSScriptRoot 'Start-Garden.ps1') -Port $Port -NoBrowser:$NoBrowser
