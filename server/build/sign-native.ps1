#requires -version 5.1
<#
.SYNOPSIS
Sign the files in an existing RokoRAG Native ZIP with Azure Artifact Signing.
.PARAMETER ZipPath
Path to the input ZIP. The signed ZIP and its SHA-256 sidecar are written beside it.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$ZipPath
)
$ErrorActionPreference = 'Stop'
if (-not (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue)) {
    throw 'uv is required. Install it with winget install --id astral-sh.uv --exact.'
}
$arguments = @('run', '--no-sync', '--project', (Split-Path $PSScriptRoot -Parent), 'python',
    (Join-Path $PSScriptRoot 'scripts/sign_native.py'), '--zip-path', $ZipPath)
& uv @arguments
exit $LASTEXITCODE
