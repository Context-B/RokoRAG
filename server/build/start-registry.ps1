#requires -version 5.1
[CmdletBinding()]
param([string]$config)
# The same lifecycle is used by the build; no separate setup or credential prompts.
$arguments = @{ registryonly = $true }
if ($config) { $arguments.config = $config }
& (Join-Path $PSScriptRoot 'build.ps1') @arguments
