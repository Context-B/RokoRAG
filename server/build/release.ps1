#requires -version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('Publish','Preflight','Remove','Audit')][string]$Action,
    [string]$Tag,
    [string]$Config,
    [string]$Notes,
    [string]$Repository = 'Context-B/RokoRAG',
    [switch]$Stable,
    [switch]$private,
    [switch]$resume,
    [switch]$Preview
)
$ErrorActionPreference = 'Stop'
if (-not (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue)) {
    Write-Error 'Required executable uv was not found on PATH. Install it: winget install --id astral-sh.uv --exact. Then reopen PowerShell.' -ErrorAction Continue
    exit 1
}
$arguments = @('run', '--no-sync', '--project', (Split-Path $PSScriptRoot -Parent), 'python',
    (Join-Path $PSScriptRoot 'scripts/manage_release.py'), $Action.ToLowerInvariant(), '--repository', $Repository)
if ($Tag) { $arguments += @('--tag', $Tag) }
if ($Config) { $arguments += @('--config', $Config) }
if ($Notes) { $arguments += @('--notes', $Notes) }
if ($Stable) { $arguments += '--stable' }
if ($private) { $arguments += '--private' }
if ($resume) { $arguments += '--resume' }
if ($Preview) { $arguments += '--preview' }
& uv @arguments
exit $LASTEXITCODE
