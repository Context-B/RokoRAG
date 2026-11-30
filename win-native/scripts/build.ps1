# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

<#
.SYNOPSIS
Builds the solution, including the agent executable and tests.
.EXAMPLE
.\scripts\build.ps1 -Configuration Release
#>
[CmdletBinding()]
param(
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Debug'
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot

# Run from the repository so dotnet uses its global.json SDK selection.
Push-Location $repositoryRoot
try {
    $stamp = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fff', [Globalization.CultureInfo]::InvariantCulture)
    & dotnet build (Join-Path $repositoryRoot 'RokoRAG.WinAgent.slnx') --configuration $Configuration "-p:NativeBuildUtc=$stamp"
    $buildExitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}

if ($buildExitCode -eq 0) {
    $selection = Join-Path $repositoryRoot '.local\selected-build.json'
    New-Item -ItemType Directory -Force -Path (Split-Path $selection) | Out-Null
    @{ configuration = $Configuration } | ConvertTo-Json | Set-Content -LiteralPath $selection
}
exit $buildExitCode
