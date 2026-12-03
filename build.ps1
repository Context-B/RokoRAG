#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('docker-win','wslc-win','native','docker-server','all')][string]$Target,
    [switch]$bundlerrImages, [switch]$bundleImages, [switch]$UseRegistry,
    [Alias('no-sign')][switch]$NoSign, [switch]$Committed, [switch]$Plan,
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
wslc-win        Windows Setup EXE + companion images TAR (includes Native)
native          Windows Native ZIP only
docker-server   Docker on Linux TAR only
all             Both full distributions, sharing the same Native build
Docker options: -bundlerrImages (default), -bundleImages, or -UseRegistry
Other options: -Plan -Committed -no-sign -Version LABEL -Config PATH -InstallerConfig PATH
"@
    return
}
$docker = $Target -in 'docker-win','docker-server','all'
$wslc = $Target -in 'wslc-win','all'
$native = $Target -ne 'docker-server'
$shipNative = $Target -in 'native','docker-win','all'
$imageOptions = [int]$bundlerrImages.IsPresent + [int]$bundleImages.IsPresent + [int]$UseRegistry.IsPresent
if ($imageOptions -gt 1 -or ($imageOptions -and !$docker)) { throw 'Select one Docker image option, on a target that ships the Docker TAR.' }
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
    $policy = if ($UseRegistry) { '--use-registry' } elseif ($bundleImages) { '--bundle-images' } else { '--bundle-own-images' }
    $nativeName = "rokorag-native-$Version-win-x64"
    $zipName = if ($NoSign) { "$nativeName.zip" } else { "$nativeName-signed.zip" }
    $tarName = "rokorag-docker-$Version-linux-amd64.tar"
    $source = if ($Committed) { "commit $revision" } else { "working tree based on $revision" }
    Write-Host "Build $Target from $source. Release label $Version."
    if ($native) { Write-Host ('Windows artifacts: ' + $(if ($NoSign) { 'unsigned development build' } else { 'signed' })) }
    if ($shipNative) { Write-Host "$dist/native/$zipName (+ .sha256)" }
    if ($docker) {
        Write-Host "$dist/docker/$tarName (+ .sha256)"
        if ($UseRegistry) {
            $registry = (Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json).imageRepositoryPrefix
            Write-Host ('Push images to ' + ($registry ?? 'the configured local development registry'))
        } elseif ($bundleImages) { Write-Host 'Bundle all runtime images. No registry pushes.' }
        else { Write-Host 'Bundle RokoRAG images. Setup pulls missing upstream images. No registry pushes.' }
    }
    if ($wslc) {
        $exe = if ($NoSign) { 'RokoRAG-Setup-unsigned-test.exe' } else { 'RokoRAG-Setup.exe' }
        $installerVersion = if ($settings) {
            & (Join-Path $build 'build-windows-installer.ps1') -ConfigPath $installerFile.FullName -PreviewVersion -OutputDirectory (Join-Path $dist 'wslc')
        } else { '<configure-installer-version>' }
        Write-Host "$dist/wslc/$exe and $dist/wslc/RokoRAG-images-$installerVersion.tar"
        Write-Host 'Installer version reserved during packaging; concurrent builds can advance it. Bundle RokoRAG images and pull missing upstream images at install. No WSLC registry pushes.'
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
                   elseif ($Target -eq 'docker-server') { @('--server-only', $policy) }
                   else { @($policy) }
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
            $wslTar = $tar
            if ($policy -ne '--bundle-own-images') {
                $wslArchives = Join-Path $work 'wslc-archives'
                Build-Archives $wslArchives @('--server-only','--bundle-own-images')
                $wslTar = Join-Path $wslArchives $tarName
            }
            $settings.NativeRelease = [IO.Directory]::CreateDirectory((Join-Path $work 'native')).FullName
            $settings.ApplicationRelease = [IO.Directory]::CreateDirectory((Join-Path $work 'application')).FullName
            & tar -xf $zip -C $settings.NativeRelease
            & tar -xf $wslTar -C $settings.ApplicationRelease
            if ($wslTar -ne $tar) {
                # Different Docker image policies require separate server packaging.
                # Catch source edits between builds before combining their outputs.
                $first = Get-Content -LiteralPath (Join-Path $settings.NativeRelease 'release-manifest.json') -Raw | ConvertFrom-Json
                $second = Get-Content -LiteralPath (Join-Path $settings.ApplicationRelease 'release-manifest.json') -Raw | ConvertFrom-Json
                foreach ($component in 'application','native','desktop') {
                    if ($first.sources.$component -ne $second.sources.$component -or
                        $first.sourceSnapshots.$component -ne $second.sourceSnapshots.$component) {
                        throw "$component source changed during the build. Rerun from a consistent checkout."
                    }
                }
            }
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
                & (Join-Path $build 'build-windows-installer.ps1') -ConfigPath $prepared -UsePreparedRelease -UnsignedForTesting:$NoSign -OutputDirectory (Join-Path $work 'installer-output') -ServerSource $setupSource -StageParent $work | Out-Host
            } catch {
                if (!$NoSign -and $_.Exception.Message.StartsWith('Windows signing or verification failed')) { Stop-Signing $_ }
                throw
            }
            $staged = Join-Path $work 'installer-output'
            $destination = $destinations['wslc']
            $publishedArchive = $null
            foreach ($archive in [IO.Directory]::EnumerateFiles($staged, 'RokoRAG-images-*.tar')) {
                $publishedArchive = Join-Path $destination ([IO.Path]::GetFileName($archive))
                [IO.File]::Move($archive, $publishedArchive)
            }
            $publishedInstaller = Join-Path $destination $exe
            [IO.File]::Move((Join-Path $staged $exe), $publishedInstaller)
        }
        if ($shipNative) { Publish-Archive $zip 'native' }
        if ($docker) { Publish-Archive $tar 'docker' }
        if ($wslc) {
            Write-Output $publishedInstaller
            if ($publishedArchive) { Write-Output $publishedArchive }
        }
        Write-Host "Completed $Target." $(if ($NoSign) { 'Windows artifacts are unsigned.' })
    } finally {
        $resolved = (Resolve-Path -LiteralPath $work).ProviderPath
        if ([IO.Path]::GetDirectoryName($resolved) -eq (Resolve-Path -LiteralPath $dist).ProviderPath -and [IO.Path]::GetFileName($resolved) -match '^\.build-[a-f0-9]{32}$') {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
