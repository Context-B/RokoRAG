#requires -version 5.1
[CmdletBinding()]
param(
    [string]$config,
    [string]$version,
    [switch]$plan,
    [switch]$registryonly,
    [switch]$committed,
    [switch]$bundleimages,
    [switch]$bundlerrimages,
    [switch]$nativeonly
)
$ErrorActionPreference = 'Stop'
try {
    if ($bundleimages -and $bundlerrimages) { throw 'Choose -bundleimages or -bundlerrimages.' }
    if ($nativeonly -and ($bundleimages -or $bundlerrimages -or $registryonly)) { throw '-nativeonly cannot be combined with image bundling or -registryonly.' }
    if ($registryonly -and $bundlerrimages) { throw '-registryonly cannot be combined with -bundlerrimages.' }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw 'uv is required. Install it with: winget install --id astral-sh.uv -e, then reopen PowerShell.'
    }
    $arguments = @('run', '--no-sync', '--project', (Split-Path $PSScriptRoot -Parent), 'python',
        (Join-Path $PSScriptRoot 'scripts/build_release.py'))
    if ($config) { $arguments += @('--config', $config) }
    if ($version) { $arguments += @('--version', $version) }
    if ($bundleimages) { $arguments += '--bundle-images' }
    if ($bundlerrimages) { $arguments += '--bundle-own-images' }
    if ($nativeonly) { $arguments += '--native-only' }
    if (-not $committed -and -not $registryonly) { $arguments += '--working-tree' }
    if ($registryonly) { $arguments += '--registry-only' }
    elseif ($plan) { $arguments += '--plan' }
    else { $arguments += '--publish' }
    $ErrorActionPreference = 'Continue'
    & uv @arguments
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
