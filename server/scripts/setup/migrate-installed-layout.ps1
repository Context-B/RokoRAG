#requires -Version 5.1
#requires -RunAsAdministrator
[CmdletBinding()]
param([string]$ProgramRoot = (Join-Path $env:ProgramFiles 'RokoRAG'))
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'install-payload.ps1')
$root = [IO.Path]::GetFullPath($ProgramRoot).TrimEnd('\')
$pointer = Join-Path $root 'current.json'
# Resume cleanup from a verified stable installation even if an earlier attempt
# retained a pointer into a partially deleted release.
$stableManifestPath = Join-Path $root 'release-manifest.json'
$stableReady = $false
if (Test-Path -LiteralPath $stableManifestPath) {
    try {
        $stableManifest = Get-Content -LiteralPath $stableManifestPath -Raw | ConvertFrom-Json
        $stableReady = @($stableManifest.files.PSObject.Properties).Count -gt 0
        foreach ($file in $stableManifest.files.PSObject.Properties) {
            if ((Get-FileHash -LiteralPath (Join-Path $root $file.Name) -Algorithm SHA256).Hash -ne $file.Value) { $stableReady = $false; break }
        }
    } catch { $stableReady = $false }
}
if (-not $stableReady -and (Test-Path -LiteralPath $pointer)) {
    $source = [IO.Path]::GetFullPath((Get-Content -LiteralPath $pointer -Raw | ConvertFrom-Json).release)
    $legacy = Join-Path $root 'releases'
    if ((Split-Path -Parent $source) -ine $legacy) { throw 'The active release is outside the installed releases directory.' }
} else {
    $source = $root
}
$manifest = Get-Content -LiteralPath (Join-Path $source 'release-manifest.json') -Raw | ConvertFrom-Json
$null = Install-ReleasePayload $source $manifest $root
# Apply only the layout fix; preserve the installed application version.
$manifestPath = Join-Path $root 'release-manifest.json'
$installed = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
foreach ($name in @('install-payload.ps1','native-payload.ps1','native-audit.ps1','runtime-account.ps1','windows.ps1')) {
    $relative = "scripts/setup/$name"
    $target = Join-Path $root $relative
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $target -Force
    $installed.files | Add-Member -NotePropertyName $relative -NotePropertyValue (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -Force
}
$installed | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
foreach ($file in $installed.files.PSObject.Properties) {
    if ((Get-FileHash -LiteralPath (Join-Path $root $file.Name) -Algorithm SHA256).Hash -ne $file.Value) { throw "Migration verification failed: $($file.Name)" }
}
foreach ($name in @('setup.ps1','start.ps1','stop.ps1','restart.ps1','uninstall.ps1','scripts/create-pairing-code.ps1')) {
    $target = Join-Path $root $name
    if (-not (Test-Path -LiteralPath $target)) { throw "Missing installed command: $name" }
    if ((Get-Content -LiteralPath $target -Raw) -match 'current\.json|releases[\\/]') { throw "Command still depends on legacy releases: $name" }
}
$service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
if ($service -and $service.PathName -ine ('"' + (Join-Path $root 'Native/RokoRAG.Agent.Host.exe') + '"')) {
    throw 'The Native service does not use the stable executable path. Legacy releases were retained.'
}
Remove-LegacyReleases $root
Write-Host "Migration complete. Pairing helper: $root\scripts\create-pairing-code.ps1"
