#requires -version 5.1

<#
.SYNOPSIS
Build RokoRAG release installers, preview a build, or prepare the registry.
.DESCRIPTION
By default, builds current working-tree sources and packages both installers.
Registry builds also push images; bundled-image builds skip registry startup and
image pushes. This command does not create a GitHub Release.
.PARAMETER config
Read build settings from the specified JSON file. By default, use build.local.json
in the build directory when present, otherwise build.json. Paths inside the
configuration are relative to that file.
.PARAMETER version
Set the label used in installer filenames and Docker image tags. Defaults to
dev-YYYYMMDD-HHMMSS (UTC). Use a Docker-tag-safe label of at most 64 characters.
This does not change the application or Native source version.
.PARAMETER plan
Show selected sources, image recipes and output paths without building or
publishing them. Combine with a build mode to preview that mode. If -registryonly
is also supplied, registry preparation takes precedence over this preview.
.PARAMETER registryonly
Prepare the local development registry and its trust configuration, or report an
explicitly configured registry, without building installers. This can change local
registry/trust setup even with -plan. Cannot be combined with -nativeonly or -bundlerrimages.
.PARAMETER committed
Build application HEAD and the configured Native revision instead of current
working-tree files. Without this switch, builds include uncommitted changes and
untracked files from both source checkouts, excluding Git-ignored files.
.PARAMETER bundleimages
Include all runtime Docker images, including CPU/GPU variants and upstream services,
in the Linux installer archive. Skip registry startup and image pushes. Setup loads
these bundled images instead of pulling runtime images from a registry. System
packages and other installation dependencies can still require network access.
Cannot be combined with -bundlerrimages or -nativeonly.
.PARAMETER bundlerrimages
Include only RokoRAG-built images and upstream images modified with our secret
adapter in the Linux archive. Skip registry startup and image pushes. Missing
unmodified upstream images are pulled during installation, so registry access is
still required for them. Overrides configuration bundleImages. Cannot be combined
with -bundleimages, -nativeonly or -registryonly.
.PARAMETER nativeonly
Run Native tests, publish Windows binaries and package only the Windows Native
installer. Does not invoke Docker, WSL, the registry or Go. Existing Docker archives
and checksums are preserved; previous Native ZIPs are replaced. Configuration
bundleImages is ignored. Use -plan to preview. Cannot be combined with image
bundling switches or -registryonly.
.PARAMETER help
Show one line per option without checking dependencies or starting a build. Alias: -h.
Help takes precedence over build switches; -helpverbose takes precedence over -help.
.PARAMETER helpverbose
Show detailed help, defaults, restrictions and examples without checking dependencies
or starting a build. Takes precedence over other supplied build switches.
PowerShell also supports -? and Get-Help .\build.ps1 -Full.
.EXAMPLE
.\build.ps1 -help
List options with a short description on each line without requiring build tools.
.EXAMPLE
.\build.ps1 -helpverbose
Show detailed option descriptions and examples without requiring build tools.
.EXAMPLE
.\build.ps1 -bundleimages
Build installers with all runtime images bundled in the Linux archive.
.EXAMPLE
.\build.ps1 -nativeonly
Build only the Windows Native installer.
.EXAMPLE
.\build.ps1 -bundlerrimages -plan
Preview a build that bundles only RokoRAG-built and modified images.
.NOTES
Choose either -bundleimages or -bundlerrimages.
-nativeonly cannot be combined with -bundleimages, -bundlerrimages or -registryonly.
-registryonly cannot be combined with -bundlerrimages.
#>
[CmdletBinding()]
param(
    [string]$config,
    [string]$version,
    [switch]$plan,
    [switch]$registryonly,
    [switch]$committed,
    [switch]$bundleimages,
    [switch]$bundlerrimages,
    [switch]$nativeonly,
    [Alias('h')][switch]$help,
    [switch]$helpverbose
)
if ($helpverbose) {
    Get-Help $PSCommandPath -Full
    return
}
if ($help) {
    @(
        '-config PATH     Read build settings from a JSON file.'
        '-version LABEL   Set the installer filename and Docker image tag label.'
        '-plan            Preview the build without building or publishing.'
        '-registryonly    Prepare or report the registry without building installers.'
        '-committed       Build committed sources instead of current working files.'
        '-bundleimages    Bundle all runtime Docker images in the Linux installer.'
        '-bundlerrimages  Bundle only RokoRAG-built and modified Docker images.'
        '-nativeonly      Build only the Windows Native installer.'
        '-help, -h        Show this compact option list.'
        '-helpverbose     Show detailed help, defaults, restrictions, and examples.'
    )
    return
}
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
