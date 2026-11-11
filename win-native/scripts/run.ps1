# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

<#
.SYNOPSIS
Runs the previously built agent executable in the foreground.
.EXAMPLE
.\scripts\run.ps1 -Configuration Release
.EXAMPLE
.\scripts\run.ps1 -AgentArguments @('--Agent:DataDirectory=D:\RokoRAGData')
#>
[CmdletBinding()]
param(
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration,

    [string[]]$AgentArguments = @()
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$selectionFile = Join-Path $repositoryRoot '.local\selected-build.json'
$selection = if (Test-Path -LiteralPath $selectionFile) { Get-Content -LiteralPath $selectionFile -Raw | ConvertFrom-Json } else { $null }
if (-not $Configuration) { $Configuration = if ($selection) { $selection.configuration } else { 'Debug' } }
if ($Configuration -notin @('Debug', 'Release')) { throw 'Unsupported saved build selection; run scripts/build.ps1 -Configuration Debug (or Release), then run scripts/run.ps1 again.' }
Write-Host "Starting Native $Configuration"
$outputDirectory = Join-Path $repositoryRoot "src\RokoRAG.Agent.Host\bin\$Configuration\net10.0"
$executable = Join-Path $outputDirectory 'RokoRAG.Agent.Host.exe'

$requiredFiles = @('RokoRAG.Agent.Host.exe', 'RokoRAG.Agent.Host.dll',
    'RokoRAG.Agent.Host.runtimeconfig.json', 'RokoRAG.Agent.Host.deps.json', 'appsettings.json')
$missingFiles = @($requiredFiles | Where-Object {
    -not (Test-Path -LiteralPath (Join-Path $outputDirectory $_) -PathType Leaf)
})
if ($missingFiles.Count -gt 0) {
    throw "Agent build output is incomplete (missing: $($missingFiles -join ', ')). Run .\scripts\build.ps1 -Configuration $Configuration first."
}

$runningAgent = Get-Process -Name 'RokoRAG.Agent.Host' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $executable } | Select-Object -First 1
if ($runningAgent) {
    throw "The Agent is already running from this build (PID $($runningAgent.Id)). Stop that instance before starting another."
}

# The host loads appsettings.json relative to its working directory.
Push-Location $outputDirectory
try {
    & $executable @AgentArguments
    $agentExitCode = $LASTEXITCODE
}
finally {
    Pop-Location
}

if ($agentExitCode -eq 20) {
    Write-Host 'Identity provisioning needs attention. In Administrator PowerShell using the intended runtime account, run:' -ForegroundColor Yellow
    Write-Host '$runtimeSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value'
    Write-Host '.\run.ps1 -agentarguments @(''--initialize-identity'', ''--runtime-sid'', $runtimeSid)'
    Write-Host 'Keep the same --Agent:DataDirectory argument if you use a custom data directory. Then run .\run.ps1 in your ordinary shell.'
}

exit $agentExitCode
