#requires -version 5.1
[CmdletBinding()]
param([string]$config)
# The same lifecycle is used by the build; no separate setup or credential prompts.
$ErrorActionPreference = 'Stop'
$server = Split-Path $PSScriptRoot -Parent
$arguments = @('run', '--no-sync', '--project', $server, 'python', (Join-Path $PSScriptRoot 'scripts/build_release.py'), '--registry-only')
if ($config) { $arguments += '--config', $config }
& uv @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
