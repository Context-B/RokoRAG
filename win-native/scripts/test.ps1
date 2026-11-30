# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

<#
.SYNOPSIS
Builds and runs the Native agent test suite.
.EXAMPLE
.\scripts\test.ps1 -Configuration Release
.EXAMPLE
.\scripts\test.ps1 -NoBuild -Filter 'FullyQualifiedName~EnterpriseChatIdentityTests'
#>
[CmdletBinding()]
param(
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Debug',
    [switch]$NoBuild,
    [string]$Filter
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$testArguments = @('test', (Join-Path $repositoryRoot 'RokoRAG.WinAgent.slnx'), '--configuration', $Configuration)
if ($NoBuild) { $testArguments += '--no-build' }
else {
    $stamp = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fff', [Globalization.CultureInfo]::InvariantCulture)
    $testArguments += "-p:NativeBuildUtc=$stamp"
}
if ($Filter) { $testArguments += @('--filter', $Filter) }

# Resolve global.json from the repository even when launched from another directory.
Push-Location $repositoryRoot
try {
    & dotnet @testArguments
    $testExitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}

exit $testExitCode
