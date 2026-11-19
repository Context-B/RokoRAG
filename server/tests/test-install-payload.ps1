#requires -version 5.1
# Exercise Native payload installation with fixture bundles to check executable
# selection and installation boundaries.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/setup/install-payload.ps1')
. (Join-Path $PSScriptRoot '../scripts/setup/native-payload.ps1')
# Unit test: use temporary directories; do not change machine permissions.
function Set-Acl { param($LiteralPath,$AclObject) }
$workspace = Join-Path ([IO.Path]::GetTempPath()) ('rokorag-payload-test-' + [guid]::NewGuid().ToString('N'))
try {
    $source = Join-Path $workspace 'download'
    New-Item -ItemType Directory -Path $source -Force | Out-Null
    'payload' | Set-Content (Join-Path $source 'setup.ps1')
    foreach ($name in @('start','stop')) { 'exit 0' | Set-Content (Join-Path $source "$name.ps1") }
    [IO.File]::WriteAllText((Join-Path $source '.release-bundle'), "1`n", [Text.UTF8Encoding]::new($false))
    $manifest = @{version='test-1'; files=@{'setup.ps1'=(Get-FileHash (Join-Path $source 'setup.ps1')).Hash}} | ConvertTo-Json -Depth 5 | ConvertFrom-Json
    foreach ($name in @('start','stop')) { $manifest.files | Add-Member -NotePropertyName "$name.ps1" -NotePropertyValue (Get-FileHash (Join-Path $source "$name.ps1")).Hash }
    $manifest.files | Add-Member -NotePropertyName '.release-bundle' -NotePropertyValue (Get-FileHash (Join-Path $source '.release-bundle')).Hash
    $manifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $source 'release-manifest.json')
    $program = Join-Path $workspace 'Program Files/RokoRAG'
    $data = Join-Path $workspace 'ProgramData/RokoRAG/installations/rokorag'
    $installed = Install-ReleasePayload $source $manifest $program $data
    if ($installed -ne $program -or (Test-Path (Join-Path $program 'current.json'))) { throw 'Installation must use stable paths.' }
    if (-not (Test-Path (Join-Path $installed 'setup.ps1'))) { throw 'Missing installed payload.' }
    foreach ($file in $manifest.files.PSObject.Properties) {
        if ((Get-FileHash (Join-Path $installed $file.Name)).Hash -ne $file.Value) { throw "Installed checksum mismatch: $($file.Name)" }
    }
    # Reproduce the interrupted migration: its marker was rewritten with a BOM.
    '1' | Set-Content (Join-Path $installed '.release-bundle') -Encoding UTF8
    $null = Install-ReleasePayload $source $manifest $program $data
    if ((Get-FileHash (Join-Path $installed '.release-bundle')).Hash -ne $manifest.files.'.release-bundle') { throw 'Interrupted migration did not repair the marker.' }
    $savedManifest = Get-Content (Join-Path $installed 'release-manifest.json') -Raw | ConvertFrom-Json
    $null = Install-ReleasePayload $installed $savedManifest $program $data
    foreach ($name in @('setup','deploy','start','stop')) {
        $launcher = Get-Content (Join-Path $program "$name.ps1") -Raw
        if ($launcher.Contains($source)) { throw 'Launcher depends on extraction path.' }
        $tokens=$null; $errors=$null
        [Management.Automation.Language.Parser]::ParseInput($launcher,[ref]$tokens,[ref]$errors) | Out-Null
        if ($errors.Count) { throw ($errors | Out-String) }
    }
    if ((Install-ReleasePayload $source $manifest $program $data) -ne $installed) { throw 'Rerun changed install path.' }
    'changed' | Set-Content (Join-Path $installed 'setup.ps1')
    $null = Install-ReleasePayload $source $manifest $program $data
    if ((Get-Content (Join-Path $installed 'setup.ps1')) -ne 'payload') { throw 'Setup did not repair the installed payload.' }
    'version-two' | Set-Content (Join-Path $source 'setup.ps1')
    $failed = $false
    try { Install-ReleasePayload $source $manifest $program $data } catch { $failed = $true }
    if (-not $failed -or (Get-Content (Join-Path $installed 'setup.ps1')) -ne 'payload') { throw 'Invalid source changed installed files.' }
    $manifest.version = 'test-2'
    $manifest.files.'setup.ps1' = (Get-FileHash (Join-Path $source 'setup.ps1')).Hash
    if ((Install-ReleasePayload $source $manifest $program $data) -ne $program) { throw 'Upgrade changed installation path.' }
    $nativeSource = Join-Path $source 'native/win-x64'
    New-Item -ItemType Directory -Path $nativeSource -Force | Out-Null
    $exe = Join-Path $nativeSource 'RokoRAG.Agent.Host.exe'
    'version-one' | Set-Content $exe
    $nativeManifest = @{native=@{executable='native/win-x64/RokoRAG.Agent.Host.exe'};files=@{
        'native/win-x64/RokoRAG.Agent.Host.exe'=(Get-FileHash $exe).Hash
    }}
    $nativeManifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $source 'release-manifest.json')
    $stable = Join-Path $program 'Native'
    Install-NativePayload $source $stable
    $stableExe = Join-Path $stable 'RokoRAG.Agent.Host.exe'
    if ((Get-Content $stableExe) -ne 'version-one') { throw 'Initial Native payload missing.' }
    'obsolete' | Set-Content (Join-Path $stable 'obsolete.dll')
    'version-two' | Set-Content $exe
    $failed = $false
    try { Install-NativePayload $source $stable } catch { $failed = $true }
    if (-not $failed -or (Get-Content $stableExe) -ne 'version-one') { throw 'Invalid upgrade changed installed Native.' }
    $nativeManifest.files['native/win-x64/RokoRAG.Agent.Host.exe'] = (Get-FileHash $exe).Hash
    $nativeManifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $source 'release-manifest.json')
    Install-NativePayload $source $stable
    if ((Get-Content $stableExe) -ne 'version-two' -or (Test-Path (Join-Path $stable 'obsolete.dll'))) {
        throw 'Native upgrade did not replace the complete payload at the stable path.'
    }
    Install-NativePayload $source $stable
    if (@(Get-ChildItem $program -Directory | Where-Object { $_.Name -match '^Native-(stage|backup)-' }).Count) {
        throw 'Native temporary directories were not cleaned up.'
    }
    $nativeManifest.version = 'test-3'
    $nativeObject = $nativeManifest | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $null = Install-ReleasePayload $source $nativeObject $program $data
    $relocated = Get-Content (Join-Path $program 'release-manifest.json') -Raw | ConvertFrom-Json
    if ($relocated.native.executable -ne 'payload/native/win-x64/RokoRAG.Agent.Host.exe') { throw 'Bundle overlaps running Native.' }
    Install-NativePayload $program $stable
    if ((Get-Content $stableExe) -ne 'version-two') { throw 'Relocated Native payload cannot be installed.' }
    $null = Install-ReleasePayload $program $relocated $program $data
    New-Item -ItemType Directory -Path (Join-Path $program 'releases/old') -Force | Out-Null
    'old' | Set-Content (Join-Path $program 'releases/old/file.txt')
    '{}' | Set-Content (Join-Path $program 'current.json')
    Remove-LegacyReleases $program
    if ((Test-Path (Join-Path $program 'releases')) -or (Test-Path (Join-Path $program 'current.json')) -or -not (Test-Path $stableExe)) { throw 'Legacy cleanup failed.' }
    $lockedDirectory = Join-Path $program 'releases/locked'
    New-Item -ItemType Directory -Path $lockedDirectory -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $program 'releases/removable') -Force | Out-Null
    '{}' | Set-Content (Join-Path $program 'current.json')
    $lockedFile = Join-Path $lockedDirectory 'locked.txt'
    $handle = [IO.File]::Open($lockedFile, [IO.FileMode]::Create, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
        Remove-LegacyReleases $program
        if (-not (Test-Path $lockedFile) -or (Test-Path (Join-Path $program 'current.json')) -or (Test-Path (Join-Path $program 'releases/removable'))) { throw 'Locked release prevented migration or unrelated cleanup.' }
    } finally { $handle.Dispose() }
    Remove-LegacyReleases $program
    if (Test-Path (Join-Path $program 'releases')) { throw 'Cleanup retry did not remove the unlocked release.' }
    Write-Host 'Permanent payload and launcher tests passed.'
} finally {
    $resolved = [IO.Path]::GetFullPath($workspace)
    if ($resolved.StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath())) -and
        [IO.Path]::GetFileName($resolved).StartsWith('rokorag-payload-test-')) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
