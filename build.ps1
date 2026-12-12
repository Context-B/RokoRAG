#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('docker-win','wslc-win','native','docker-server','all')][string]$Target,
    [Alias('no-sign')][switch]$NoSign, [switch]$ExcludeHelp, [switch]$Committed, [switch]$Plan,
    [string]$Version = ('dev-' + [datetime]::UtcNow.ToString('yyyyMMdd-HHmmssfff')),
    [string]$Config, [string]$InstallerConfig,
    [Alias('h')][switch]$Help
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (!$Target -or $Help) {
    @"
Usage: .\build.ps1 TARGET [options]
docker-win      Docker on Linux TAR + Windows Native ZIP
wslc-win        Windows Setup EXE (includes Native)
native          Windows Native ZIP only
docker-server   Docker on Linux TAR only
all             Both full distributions, sharing the same Native build
Images: registry pulls pinned by release digest.
WSLC option: -ExcludeHelp embeds a local "No help" page.
Other options: -Plan -Committed -no-sign -Version LABEL -Config PATH -InstallerConfig PATH
"@
    return
}
$docker = $Target -in 'docker-win','docker-server','all'
$wslc = $Target -in 'wslc-win','all'
$native = $Target -ne 'docker-server'
$shipNative = $Target -in 'native','docker-win','all'
if ($ExcludeHelp -and !$wslc) { throw '-ExcludeHelp applies to wslc-win and all.' }
if (!$native -and $NoSign) { throw 'docker-server has no Windows artifacts to sign.' }
if ($Version -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$') { throw 'Use a release label suitable for a Docker tag (up to 64 characters).' }
$repoRoot = git -C $PSScriptRoot rev-parse --show-toplevel
$build = Join-Path $repoRoot 'server/build'
$dist = Join-Path $build 'dist'
$server = Split-Path $build -Parent
$revision = git -C $PSScriptRoot rev-parse HEAD
$entry = [IO.Path]::GetRelativePath($PWD.ProviderPath, $PSCommandPath)
if (!$entry.StartsWith('.') -and ![IO.Path]::IsPathRooted($entry)) { $entry = ".\$entry" }
if ($entry -match '[^a-zA-Z0-9_./:\\-]') { $entry = "& '" + $entry.Replace("'","''") + "'" }
$retry = @($entry, $Target)
foreach ($key in $PSBoundParameters.Keys) {
    if ($key -in 'Target','NoSign','Plan','Help') { continue }
    $value = $PSBoundParameters[$key]
    if ($value -is [switch]) { if ($value) { $retry += "-$key" } }
    else { $retry += "-$key", ("'" + $value.Replace("'","''") + "'") }
}
$retry += '-no-sign'
function Stop-Signing([string]$Reason) {
    throw "$Reason`nFor a customer release, resolve the signing error and rerun the original command.`nFor a development build, you can build unsigned by running:`n  $($retry -join ' ')"
}
. (Join-Path $build 'scripts/build-output.ps1')
$destinations = @{}
if ($docker) { $destinations.docker = Join-Path $dist 'docker' }
if ($shipNative) { $destinations.native = Join-Path $dist 'native' }
if ($wslc) { $destinations.wslc = Join-Path $dist 'wslc' }
Invoke-BuildOutput $destinations -Preview:$Plan {
    if ($wslc) {
        if (!$InstallerConfig) { $InstallerConfig = Join-Path $build 'windows-installer.local.json' }
        if (Test-Path -LiteralPath $InstallerConfig) {
            $installerFile = Get-Item -LiteralPath $InstallerConfig
            $settings = Get-Content -LiteralPath $installerFile.FullName -Raw | ConvertFrom-Json -AsHashtable
            foreach ($key in 'Wix','PythonRuntimeZip','UpgradeFromManifest','ReleaseBuildConfig') {
                if ($settings[$key]) { $settings[$key] = [IO.Path]::GetFullPath($settings[$key], $installerFile.DirectoryName) }
            }
        } elseif (!$Plan) { throw "Configure $InstallerConfig using windows-installer.example.json." }
    }
    if (!$Config) {
        $Config = if ($wslc -and $settings.ReleaseBuildConfig) { $settings.ReleaseBuildConfig }
                  elseif ($wslc) { Join-Path $build 'windows-release.json' }
                  elseif (Test-Path (Join-Path $build 'build.local.json')) { Join-Path $build 'build.local.json' }
                  else { Join-Path $build 'build.json' }
    }
    $Config = (Get-Item -LiteralPath $Config).FullName
    $nativeName = "rokorag-native-$Version-win-x64"
    $zipName = if ($NoSign) { "$nativeName.zip" } else { "$nativeName-signed.zip" }
    $tarName = "rokorag-docker-$Version-linux-amd64.tar"
    $source = if ($Committed) { "commit $revision" } else { "working tree based on $revision" }
    Write-Host "Build $Target from $source. Release label $Version."
    if ($native) { Write-Host ('Windows artifacts: ' + $(if ($NoSign) { 'unsigned development build' } else { 'signed' })) }
    if ($shipNative) { Write-Host "$dist/native/$zipName (+ .sha256)" }
    if ($docker) {
        Write-Host "$dist/docker/$tarName (+ .sha256)"
        $publication = if ($env:ROKORAG_IMAGE_REPOSITORY) { $env:ROKORAG_IMAGE_REPOSITORY }
                       elseif (!$Committed) { '<set ROKORAG_IMAGE_REPOSITORY for a working-tree build>' }
                       else { (Get-Content -Raw $Config | ConvertFrom-Json).imageRepositoryPrefix }
        Write-Host "Image publication target: $publication"
    }
    if ($wslc) {
        $exe = Get-SetupFileName '<installer-version>' -Unsigned:$NoSign
        Write-Host "$dist/wslc/$exe (registry-backed installer)"
        Write-Host ('Embedded Help: ' + $(if ($ExcludeHelp) { 'No help (placeholder)' } else { 'full operator guide' }))
    }
    if ($Plan) { return }
    if ($native -and !$NoSign) {
        foreach ($key in 'ROKORAG_SIGNTOOL','ROKORAG_ARTIFACT_SIGNING_DLIB','ROKORAG_ARTIFACT_SIGNING_METADATA') {
            $value = [Environment]::GetEnvironmentVariable($key)
            if (!$value -or !(Test-Path -LiteralPath $value -PathType Leaf)) {
                Stop-Signing "Signing prerequisite failed for $zipName. $key must point to an existing file."
            }
        }
    }
    # Keep build intermediates on the artifact volume; image archives can exceed the system TEMP drive.
    $work = Join-Path $dist ('.build-' + [guid]::NewGuid().ToString('N'))
    $archives = Join-Path $work 'archives'
    function Build-Archives([string]$Destination, [string[]]$Options) {
        [string[]]$sourceArgs = if ($Committed) { @('--app-revision', $revision) } else { @('--working-tree') }
        & uv run --no-sync --project $server python (Join-Path $build 'scripts/build_release.py') --publish --config $Config --version $Version --output-directory $Destination --work-directory $work @sourceArgs @Options
    }
    function Publish-Archive([string]$File, [string]$Category) {
        $directory = [IO.Directory]::CreateDirectory((Join-Path $dist $Category)).FullName
        $targetPath = Join-Path $directory ([IO.Path]::GetFileName($File))
        $sidecar = "$targetPath.sha256"
        [IO.File]::Move("$File.sha256", $sidecar)
        [IO.File]::Move($File, $targetPath)
    }
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $options = if ($Target -eq 'native') { @('--native-only') }
                   elseif ($Target -eq 'docker-server') { @('--server-only') }
                   else { @() }
        if ($ExcludeHelp) { $options = @($options | Where-Object { $_ }) + @('--exclude-wslc-help-source') }
        Build-Archives $archives $options
        $tar = Join-Path $archives $tarName
        if ($native) {
            $zip = Join-Path $archives "$nativeName.zip"
            if (!$NoSign) {
                try { & uv run --no-sync --project $server python (Join-Path $build 'scripts/sign_native.py') --zip-path $zip }
                catch { Stop-Signing "Signing or verifying $zip failed. $_" }
                $zip = Join-Path $archives $zipName
            }
        }
        if ($wslc) {
            $settings.NativeRelease = [IO.Directory]::CreateDirectory((Join-Path $work 'native')).FullName
            $settings.ApplicationRelease = [IO.Directory]::CreateDirectory((Join-Path $work 'application')).FullName
            & tar -xf $zip -C $settings.NativeRelease
            & tar -xf $tar -C $settings.ApplicationRelease

            $prepared = Join-Path $work 'prepared.json'
            $settings | ConvertTo-Json | Set-Content -LiteralPath $prepared
            $setupSource = $server
            if ($Committed) {
                $snapshot = Join-Path $work 'source.tar'
                & git -C $PSScriptRoot archive -o $snapshot $revision server
                $setupSource = Join-Path $work 'server'
                & tar -xf $snapshot -C $work
            }
            try {
                & (Join-Path $build 'build-windows-installer.ps1') -ConfigPath $prepared -UsePreparedRelease -ExcludeHelp:$ExcludeHelp -UnsignedForTesting:$NoSign -OutputDirectory (Join-Path $work 'installer-output') -ServerSource $setupSource -StageParent $work | Out-Host
            } catch {
                if (!$NoSign -and $_.Exception.Message.StartsWith('Windows signing or verification failed')) { Stop-Signing $_ }
                throw
            }
            $staged = Join-Path $work 'installer-output'
            $destination = $destinations['wslc']

            # The packager reserves the MSI version independently of the image release label.
            $bundles = @(Get-ChildItem -LiteralPath $staged -Filter 'RokoRAG-Setup-*.exe' -File)
            if ($bundles.Count -ne 1) { throw 'Expected one versioned WSLC installer from the packager.' }
            $publishedInstaller = Join-Path $destination $bundles[0].Name
            [IO.File]::Move($bundles[0].FullName, $publishedInstaller)
        }
        if ($shipNative) { Publish-Archive $zip 'native' }
        if ($docker) { Publish-Archive $tar 'docker' }
        if ($wslc) {
            Write-Output $publishedInstaller
        }
        Write-Host "Completed $Target." $(if ($NoSign) { 'Windows artifacts are unsigned.' })
    } finally {
        $resolved = (Resolve-Path -LiteralPath $work).ProviderPath
        if ([IO.Path]::GetDirectoryName($resolved) -eq (Resolve-Path -LiteralPath $dist).ProviderPath -and [IO.Path]::GetFileName($resolved) -match '^\.build-[a-f0-9]{32}$') {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
