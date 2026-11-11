# Functions only; invoked by Windows setup after its administrator check.
function Install-ReleasePayload([string]$SourceRoot, $Manifest,
    [string]$ProgramRoot = (Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG'),
    [string]$StateRoot = (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\installations\rokorag')) {
    $version = [string]$Manifest.version
    if ($version -notmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$') { throw 'Invalid release version.' }
    $homeDirectory = $ProgramRoot
    $dataDirectory = $StateRoot
    $required = @{}
    $releaseBytes = [long]0
    $nativeBytes = [long]0
    foreach ($file in $Manifest.files.PSObject.Properties) {
        $source = [IO.Path]::GetFullPath((Join-Path $SourceRoot $file.Name))
        if (-not $source.StartsWith([IO.Path]::GetFullPath($SourceRoot).TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Invalid release file path.'
        }
        $size = (Get-Item -LiteralPath $source).Length
        $installedFile = Join-Path $homeDirectory ($file.Name -replace '^native/', 'payload/native/')
        if (-not (Test-Path -LiteralPath $installedFile)) { $releaseBytes += $size }
        if ($file.Name.StartsWith('native/win-x64/')) { $nativeBytes += $size }
    }
    $programDrive = [IO.Path]::GetPathRoot([IO.Path]::GetFullPath($homeDirectory))
    $dataDrive = [IO.Path]::GetPathRoot([IO.Path]::GetFullPath($dataDirectory))
    $required[$programDrive] = $releaseBytes + 2*$nativeBytes + 1GB
    if (-not $required.ContainsKey($dataDrive)) { $required[$dataDrive] = [long]0 }
    $required[$dataDrive] += 1GB
    Write-Host 'Minimum additional free space for this installation (bundle copy, Native staging, and state headroom):'
    foreach ($drive in $required.Keys) {
        $disk = [IO.DriveInfo]::new($drive)
        Write-Host ('  {0}: need {1:N2} GiB; available {2:N2} GiB' -f $drive, ($required[$drive]/1GB), ($disk.AvailableFreeSpace/1GB))
        if ($disk.AvailableFreeSpace -lt $required[$drive]) { throw "Insufficient installation space on $drive. Free space or expand the volume, then rerun setup." }
    }
    New-Item -ItemType Directory -Force -Path $homeDirectory,$dataDirectory | Out-Null
    # Settings, enrollment tokens and recovery journals are administrator-owned.
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @('S-1-5-18','S-1-5-32-544')) {
        $identity = New-Object Security.Principal.SecurityIdentifier($sid)
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $dataDirectory -AclObject $acl
    $destination = [IO.Path]::GetFullPath($homeDirectory)
    New-Item -ItemType Directory -Force -Path $destination | Out-Null
    # Verify the complete input before replacing any installed maintenance files.
    foreach ($file in $Manifest.files.PSObject.Properties) {
        if ((Get-FileHash -LiteralPath (Join-Path $SourceRoot $file.Name) -Algorithm SHA256).Hash -ne $file.Value) {
            throw "Release file checksum mismatch: $($file.Name)"
        }
    }
    $installedManifest = $Manifest | ConvertTo-Json -Depth 100 | ConvertFrom-Json
    $installedFiles = [ordered]@{}
    foreach ($file in $Manifest.files.PSObject.Properties) {
        # Windows paths are case-insensitive; keep bundle binaries outside Native.
        $relative = $file.Name -replace '^native/', 'payload/native/'
        $target = [IO.Path]::GetFullPath((Join-Path $destination $relative))
        if (-not $target.StartsWith($destination.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid release file path.' }
        $source = [IO.Path]::GetFullPath((Join-Path $SourceRoot $file.Name))
        if ($source -ine $target) {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
            Copy-Item -LiteralPath $source -Destination $target -Force
        }
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $file.Value) { throw "Installed file verification failed: $target" }
        $installedFiles[$relative] = $file.Value
    }
    $installedManifest.files = [pscustomobject]$installedFiles
    if ($installedManifest.PSObject.Properties['native']) {
        $installedManifest.native.executable = $installedManifest.native.executable -replace '^native/', 'payload/native/'
    }
    $installedManifest | ConvertTo-Json -Depth 100 | Set-Content -LiteralPath (Join-Path $destination 'release-manifest.json') -Encoding UTF8
    # A manifest-listed marker was already copied and verified byte-for-byte.
    # Rewriting it with Set-Content changes its encoding/newlines in PowerShell 5.1.
    if (-not $installedFiles.Contains('.release-bundle')) {
        $markerSource = [IO.Path]::GetFullPath((Join-Path $SourceRoot '.release-bundle'))
        $markerTarget = Join-Path $destination '.release-bundle'
        if (Test-Path -LiteralPath $markerSource) {
            if ($markerSource -ine $markerTarget) { Copy-Item -LiteralPath $markerSource -Destination $markerTarget -Force }
        } else {
            [IO.File]::WriteAllText($markerTarget, "1`n", [Text.UTF8Encoding]::new($false))
        }
    }
    # Setup and lifecycle launchers come from the bundle and resolve PSScriptRoot.
    @'
$ErrorActionPreference = 'Stop'
throw 'Docker deployment runs on the Linux host. Use setup.ps1 to maintain Windows Native.'
'@ | Set-Content -LiteralPath (Join-Path $destination 'deploy.ps1') -Encoding UTF8
    Write-Host "Installed application: $destination"
    Write-Host "Installation state: $dataDirectory"
    return $destination
}

# Call only after the stable payload has been verified and setup has succeeded.
function Remove-LegacyReleases([string]$ProgramRoot) {
    $root = [IO.Path]::GetFullPath($ProgramRoot).TrimEnd('\')
    $legacy = [IO.Path]::GetFullPath((Join-Path $root 'releases'))
    if ((Split-Path -Parent $legacy) -ine $root) { throw 'Invalid legacy release directory.' }
    if (Test-Path -LiteralPath $legacy) {
        if ((Get-Item -LiteralPath $legacy).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Legacy releases must not be a link.' }
        $links = @(Get-ChildItem -LiteralPath $legacy -Recurse -Force | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
        if ($links.Count) { throw 'Legacy releases contain links; cleanup requires manual review.' }
        # Commit the stable layout before best-effort garbage collection. A lock
        # must never leave current.json pointing into a partly deleted release.
        $pointer = Join-Path $root 'current.json'
        if (Test-Path -LiteralPath $pointer) { Remove-Item -LiteralPath $pointer -Force }
        foreach ($entry in @(Get-ChildItem -LiteralPath $legacy -Force)) {
            $target = [IO.Path]::GetFullPath($entry.FullName)
            if ((Split-Path -Parent $target) -ine $legacy) { throw 'Invalid legacy cleanup target.' }
            try { Remove-Item -LiteralPath $target -Recurse -Force -ErrorAction Stop }
            catch { Write-Warning "Installation is ready; old files remain at $target. Close programs using that folder and rerun migration to retry cleanup. $($_.Exception.Message)" }
        }
        if (-not @(Get-ChildItem -LiteralPath $legacy -Force).Count) {
            try { Remove-Item -LiteralPath $legacy -Force -ErrorAction Stop }
            catch { Write-Warning "Installation is ready; the empty releases folder is still in use. Rerun migration after closing programs using it." }
        }
    }
    $pointer = Join-Path $root 'current.json'
    if (Test-Path -LiteralPath $pointer) { Remove-Item -LiteralPath $pointer -Force }
}
