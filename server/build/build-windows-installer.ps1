#Requires -Version 7.4
# Build the working-tree release and package it for Windows.
[CmdletBinding(DefaultParameterSetName = 'Config')]
param(
    [Parameter(ParameterSetName = 'Config')][string]$ConfigPath = (Join-Path $PSScriptRoot 'windows-installer.local.json'),
    [Parameter(ParameterSetName = 'Config')][switch]$UsePreparedRelease,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$NativeRelease,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$ApplicationRelease,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$PythonRuntimeZip,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$PythonRuntimeSha256,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$Version,
    [Parameter(ParameterSetName = 'Explicit')][string]$UpgradeFrom,
    [Parameter(ParameterSetName = 'Explicit')][string]$UpgradeFromManifest,
    [Parameter(Mandatory, ParameterSetName = 'Explicit')][string]$Wix,
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'dist'),
    [switch]$UnsignedForTesting
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($PSCmdlet.ParameterSetName -eq 'Config') {
    if (!(Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
        throw "Installer build configuration not found: $ConfigPath. Copy windows-installer.example.json to windows-installer.local.json and set the local release inputs."
    }
    $configFile = Get-Item -LiteralPath $ConfigPath
    $settings = Get-Content -LiteralPath $configFile.FullName -Raw | ConvertFrom-Json -AsHashtable
    if ($settings -isnot [System.Collections.IDictionary]) { throw "Expected a JSON object in $($configFile.FullName)." }
    $paths = @('PythonRuntimeZip', 'Wix')
    if ($UsePreparedRelease) { $paths += 'NativeRelease', 'ApplicationRelease' }
    $required = $paths + @('PythonRuntimeSha256', 'Version')
    foreach ($key in $settings.Keys) {
        if ($key -notin ($required + @('NativeRelease', 'ApplicationRelease', 'ReleaseBuildConfig', 'UpgradeFrom', 'UpgradeFromManifest', 'UpgradeInstalledRelease'))) {
            throw "Unknown installer build setting '$key' in $($configFile.FullName)."
        }
    }
    foreach ($key in $required) {
        if ($settings[$key] -isnot [string] -or [string]::IsNullOrWhiteSpace($settings[$key])) {
            throw "Set '$key' to a nonempty string in $($configFile.FullName)."
        }
    }
    foreach ($key in $paths + @('UpgradeFromManifest', 'ReleaseBuildConfig')) {
        if ($settings[$key]) {
            if ($settings[$key] -isnot [string]) { throw "Set '$key' to a path in $($configFile.FullName)." }
            $settings[$key] = [IO.Path]::GetFullPath($settings[$key], $configFile.DirectoryName)
        }
    }
    $NativeRelease = $settings.NativeRelease
    $ApplicationRelease = $settings.ApplicationRelease
    $PythonRuntimeZip = $settings.PythonRuntimeZip
    $PythonRuntimeSha256 = $settings.PythonRuntimeSha256
    $Version = $settings.Version
    $UpgradeFrom = $settings.UpgradeFrom
    $UpgradeFromManifest = $settings.UpgradeFromManifest
    $Wix = $settings.Wix
    if ($settings.Contains('UpgradeInstalledRelease') -and $settings.UpgradeInstalledRelease -isnot [bool]) {
        throw 'UpgradeInstalledRelease must be true or false.'
    }
    if ($settings.UpgradeInstalledRelease) {
        if ($UpgradeFrom -or $UpgradeFromManifest) { throw 'Choose either UpgradeInstalledRelease or an explicit upgrade source.' }
        $setupRoot = Join-Path $env:LOCALAPPDATA 'RokoRAG/setup'
        $activeFile = Join-Path $setupRoot 'active-release.json'
        if (Test-Path -LiteralPath $activeFile) {
            $active = Get-Content -LiteralPath $activeFile -Raw | ConvertFrom-Json
            if ($active.Version -notmatch '^\d+\.\d+\.\d+$' -or $active.Id -notmatch ('^[A-Fa-f0-9]{64}-' + [regex]::Escape($active.Version) + '$')) {
                throw 'The active installation has an invalid release identifier.'
            }
            $UpgradeFrom = $active.Version
            $UpgradeFromManifest = Join-Path $setupRoot "releases/$($active.Id)/payload/release-manifest.json"
            if (((Get-FileHash -LiteralPath $UpgradeFromManifest).Hash + '-' + $UpgradeFrom) -ne $active.Id) {
                throw 'The installed release manifest does not match the active release identifier.'
            }
            $previous = [version]$UpgradeFrom
            if ([version]$Version -le $previous) { $Version = '{0}.{1}.{2}' -f $previous.Major, $previous.Minor, ($previous.Build + 1) }
            Write-Host "Building installer $Version for the active local release $UpgradeFrom."
        }
    }
}
if ($PythonRuntimeSha256 -notmatch '^[a-fA-F0-9]{64}$') { throw 'PythonRuntimeSha256 must be a 64-character SHA-256 checksum.' }
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or ($UpgradeFrom -and $UpgradeFrom -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$')) {
    throw 'Installer versions must have three numeric components, for example 0.2.2.'
}
if ($UpgradeFrom -and [version]$UpgradeFrom -ge [version]$Version) { throw 'The supported source version must precede this installer version.' }
if ([bool]$UpgradeFrom -ne [bool]$UpgradeFromManifest) { throw 'Supply both UpgradeFrom and the qualified source release manifest.' }
$upgradeFromId = if ($UpgradeFrom) { (Get-FileHash -LiteralPath $UpgradeFromManifest -Algorithm SHA256).Hash + '-' + $UpgradeFrom }
$server = Split-Path $PSScriptRoot -Parent
$installer = Join-Path $server 'deployment/windows-installer'
$stage = Join-Path $env:TEMP ('rokorag-windows-bundle-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null
$output = [IO.Path]::GetFullPath($OutputDirectory, $PWD.ProviderPath)
New-Item -ItemType Directory -Path $output -Force | Out-Null

function Read-VerifiedRelease([string]$Root, [string]$Kind) {
    # Only files declared by the release are eligible for inclusion.
    $manifest = Get-Content -LiteralPath (Join-Path $Root 'release-manifest.json') -Raw | ConvertFrom-Json -AsHashtable
    $protocol = $manifest.compatibility.deploymentProtocol
    if ($manifest.schemaVersion -ne 1 -or $manifest.artifact -ne $Kind -or
        ($protocol -isnot [int] -and $protocol -isnot [long]) -or $protocol -lt 1 -or !$manifest.files.Count) {
        throw "Invalid $Kind release manifest."
    }
    foreach ($entry in $manifest.files.GetEnumerator()) {
        $parent = [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetFullPath($Root)) + [IO.Path]::DirectorySeparatorChar
        $target = [IO.Path]::GetFullPath((Join-Path $Root $entry.Key))
        if (!$target.StartsWith($parent, [StringComparison]::OrdinalIgnoreCase) -or
            (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $entry.Value) { throw "Invalid release file: $($entry.Key)" }
    }
    return $manifest
}

function Copy-VerifiedRelease($Manifest, [string]$Source, [string]$Destination) {
    foreach ($relative in @('release-manifest.json') + @($Manifest.files.Keys)) {
        $target = Join-Path $Destination $relative
        New-Item -ItemType Directory -Force -Path (Split-Path $target -Parent) | Out-Null
        Copy-Item -LiteralPath (Join-Path $Source $relative) -Destination $target
    }
}

function Sign-WindowsFile([string]$Path) {
    if ($UnsignedForTesting) { return }
    foreach ($name in 'ROKORAG_SIGNTOOL','ROKORAG_ARTIFACT_SIGNING_DLIB','ROKORAG_ARTIFACT_SIGNING_METADATA') {
        if (!(Test-Path -LiteralPath ([Environment]::GetEnvironmentVariable($name)) -PathType Leaf)) { throw "Configure $name before building a signed bundle." }
    }
    & $env:ROKORAG_SIGNTOOL sign /fd SHA256 /tr http://timestamp.acs.microsoft.com /td SHA256 /dlib $env:ROKORAG_ARTIFACT_SIGNING_DLIB /dmdf $env:ROKORAG_ARTIFACT_SIGNING_METADATA $Path
    & $env:ROKORAG_SIGNTOOL verify /pa /tw $Path
}

function Get-VerifiedRuntime($File, [string]$Name) {
    # Burn downloads these same bytes at install time and checks the published hash.
    if (!$File -or $File.url -notmatch '^https://(?:builds\.dotnet\.microsoft\.com|download\.visualstudio\.microsoft\.com|dotnetcli\.blob\.core\.windows\.net)/' -or
        $File.hash -notmatch '^[a-fA-F0-9]{128}$') { throw "Missing Microsoft metadata for the $Name runtime." }
    $local = Join-Path $stage "$Name.exe"
    Invoke-WebRequest -Uri $File.url -OutFile $local -TimeoutSec 900
    $signature = Get-AuthenticodeSignature -LiteralPath $local
    if ((Get-FileHash -LiteralPath $local -Algorithm SHA512).Hash -ne $File.hash -or $signature.Status -ne 'Valid' -or
        $signature.SignerCertificate.Subject -notmatch '(^|,\s*)(?:CN|O)=Microsoft Corporation(,|$)') {
        throw "The $Name runtime did not pass Microsoft signature and checksum verification."
    }
    return @('-d', "${Name}Url=$($File.url)", '-d', "${Name}Hash=$($File.hash)", '-d', "${Name}Size=$((Get-Item $local).Length)")
}

function Write-UserComponents([string]$Source, [string]$Destination) {
    # Windows Installer requires HKCU key paths for components in a user's profile.
    $namespace = 'http://wixtoolset.org/schemas/v4/wxs'
    $settings = [Xml.XmlWriterSettings]::new()
    $settings.Indent = $true
    $writer = [Xml.XmlWriter]::Create($Destination, $settings)
    $componentIds = [Collections.Generic.List[string]]::new()
    function Element([string]$Name, [hashtable]$Attributes = @{}) {
        $writer.WriteStartElement('', $Name, $namespace)
        foreach ($attribute in $Attributes.GetEnumerator()) { $writer.WriteAttributeString($attribute.Key, [string]$attribute.Value) }
    }
    function Add-Directory([IO.DirectoryInfo]$Directory) {
        $relative = [IO.Path]::GetRelativePath($Source, $Directory.FullName).ToLowerInvariant()
        $hash = [Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes('RokoRAG.Application:' + $relative))
        $id = 'User' + [Convert]::ToHexString($hash).Substring(0,32)
        $guid = [guid]::new([byte[]]$hash[0..15]).ToString()
        if ($relative -ne '.') { Element 'Directory' @{Id="Dir$id";Name=$Directory.Name} }
        Element 'Component' @{Id=$id;Guid=$guid}
        foreach ($file in Get-ChildItem -LiteralPath $Directory.FullName -File -Force | Sort-Object Name) {
            Element 'File' @{Source=$file.FullName}
            $writer.WriteEndElement()
        }
        Element 'RegistryValue' @{Root='HKCU';Key='Software\Context B\RokoRAG\Installer Components';Name=$id;Value='1';Type='integer';KeyPath='yes'}
        $writer.WriteEndElement()
        Element 'RemoveFolder' @{Id="Remove$id";On='uninstall'}
        $writer.WriteEndElement()
        $writer.WriteEndElement()
        $componentIds.Add($id)
        foreach ($child in Get-ChildItem -LiteralPath $Directory.FullName -Directory -Force | Sort-Object Name) { Add-Directory $child }
        if ($relative -ne '.') { $writer.WriteEndElement() }
    }
    try {
        Element 'Wix'
        Element 'Fragment'
        Element 'DirectoryRef' @{Id='AppPrograms'}
        Add-Directory (Get-Item -LiteralPath $Source)
        $writer.WriteEndElement()
        Element 'ComponentGroup' @{Id='ApplicationFiles'}
        foreach ($id in $componentIds) {
            Element 'ComponentRef' @{Id=$id}
            $writer.WriteEndElement()
        }
        $writer.WriteEndElement()
        $writer.WriteEndElement()
        $writer.WriteEndElement()
    } finally { $writer.Dispose() }
}

if ($PSCmdlet.ParameterSetName -eq 'Config' -and !$UsePreparedRelease) {
    # Only consume archives produced by this invocation. A failed build must
    # never fall back to a previous release directory or a shared dist archive.
    $releaseConfig = $settings.ReleaseBuildConfig ?? (Join-Path $PSScriptRoot 'windows-release.json')
    $label = "windows-$Version-" + [guid]::NewGuid().ToString('N')
    $archives = Join-Path $stage 'archives'
    Write-Host "Building application images and Native from the working tree ($label)."
    & uv run --no-sync --project $server python (Join-Path $PSScriptRoot 'scripts/build_release.py') --working-tree --publish --config $releaseConfig --version $label --output-directory $archives
    $zip = Join-Path $archives "rokorag-native-$label-win-x64.zip"
    if (!$UnsignedForTesting) {
        & uv run --no-sync --project $server python (Join-Path $PSScriptRoot 'scripts/sign_native.py') --zip-path $zip
        $zip = Join-Path $archives "rokorag-native-$label-win-x64-signed.zip"
    }
    $NativeRelease = Join-Path $stage 'native-release'
    $ApplicationRelease = Join-Path $stage 'application-release'
    New-Item -ItemType Directory -Path $NativeRelease,$ApplicationRelease | Out-Null
    & tar -xf $zip -C $NativeRelease
    & tar -xf (Join-Path $archives "rokorag-docker-$label-linux-amd64.tar") -C $ApplicationRelease
}
$nativePath = (Resolve-Path -LiteralPath $NativeRelease).Path
$appPath = (Resolve-Path -LiteralPath $ApplicationRelease).Path
$native = Read-VerifiedRelease $nativePath 'native'
$application = Read-VerifiedRelease $appPath 'docker'
Write-Host "Packaging application release $($application.version) from $appPath"
if ($native.version -ne $application.version -or $native.compatibility.nativeRelease -ne $application.compatibility.nativeRelease -or
    $native.compatibility.deploymentProtocol -ne $application.compatibility.deploymentProtocol -or
    $native.sources.native -ne $application.sources.native -or $application.platform -ne 'linux/amd64') {
    throw 'Use the Native and x64 application payloads from the same RokoRAG release.'
}
if (!$native.files.Contains($native.native.executable)) { throw 'The Native executable is missing from the release manifest.' }
if (!$UnsignedForTesting -and (Get-AuthenticodeSignature -LiteralPath (Join-Path $nativePath $native.native.executable)).Status -ne 'Valid') {
    throw 'Use a signed Native release for customer installer builds.'
}
foreach ($variants in $application.images.Values) {
    foreach ($image in $variants.Values) {
        if ($image.reference -notmatch '@sha256:[a-f0-9]{64}$') { throw 'Use a published, digest-pinned registry release for the Windows installer.' }
    }
}
if ($application.imageArchive) { throw 'Use the registry-only release for this installer. Images are pulled during setup.' }
if (!(Select-String -LiteralPath (Join-Path $appPath 'scripts/deployment/windows_plan.py') -SimpleMatch "'--installer-input'" -Quiet)) {
    throw 'Build a coordinated release that includes Windows installer support.'
}
if ((Get-FileHash -LiteralPath $PythonRuntimeZip -Algorithm SHA256).Hash -ne $PythonRuntimeSha256) { throw 'The Python runtime archive checksum did not match.' }

$app = Join-Path $stage 'application'
$machine = Join-Path $stage 'machine'
$bootstrapper = Join-Path $stage 'bootstrapper'
& dotnet publish (Join-Path $server 'deployment/windows-bootstrapper/RokoRAG.Bootstrapper.csproj') -c Release -r win-x64 -o $bootstrapper
Sign-WindowsFile (Join-Path $bootstrapper 'RokoRAG.Bootstrapper.exe')
# Compile Setup and its deployment helper in this build's empty workspace.
# MSI compares numeric file versions, even when two bundles have the same release number.
# Start above the legacy 1.0.0.0, with UTC days, minutes and milliseconds within
# the minute so each component fits in a Windows 16-bit version field.
$built = [DateTime]::UtcNow
$days = ($built.Date - [DateTime]::new(2026, 1, 1)).Days
$fileVersion = '2.{0}.{1}.{2}' -f $days, ($built.Hour * 60 + $built.Minute), ($built.Second * 1000 + $built.Millisecond)
& dotnet publish (Join-Path $installer 'RokoRAG.Setup.csproj') -c Release -r win-x64 --self-contained false -o $app `
    --artifacts-path (Join-Path $stage 'dotnet') "-p:FileVersion=$fileVersion" "-p:InformationalVersion=$Version"
foreach ($file in 'RokoRAG.Setup.dll', 'rokorag-deploy.dll', 'RokoRAG.Setup.exe', 'rokorag-deploy.exe') {
    if ((Get-Item -LiteralPath (Join-Path $app $file)).VersionInfo.FileVersion -ne $fileVersion) {
        throw "The published $file does not carry this build's MSI file version $fileVersion."
    }
}
Copy-VerifiedRelease $application $appPath (Join-Path $app 'payload')
Copy-VerifiedRelease $native $nativePath (Join-Path $machine 'native-release')
foreach ($script in 'machine.ps1','native-upgrade.ps1') {
    Copy-Item -LiteralPath (Join-Path $installer $script) -Destination $machine
}
$setup = Join-Path $machine 'setup'
New-Item -ItemType Directory -Path $setup | Out-Null
foreach ($file in 'runtime-account.ps1','wsl-account.ps1','native-audit.ps1','native-payload.ps1','runtime-security.cs') {
    Copy-Item -LiteralPath (Join-Path $server "scripts/setup/$file") -Destination $setup
}
foreach ($file in (Get-ChildItem -LiteralPath $setup -Filter '*.ps1' -File), (Get-ChildItem -LiteralPath $machine -Filter '*.ps1' -File)) {
    foreach ($script in $file) { Sign-WindowsFile $script.FullName }
}

$python = Join-Path $app 'payload/python'
Expand-Archive -LiteralPath $PythonRuntimeZip -DestinationPath $python
Set-Content -LiteralPath (Join-Path $python 'python313._pth') -Encoding ascii -Value @('python313.zip','.','..','Lib\site-packages','import site')
$requirements = Join-Path $stage 'requirements.txt'
& uv export --project $appPath --frozen --no-dev --no-default-groups --extra model-gateway --no-emit-project --output-file $requirements | Out-Null
& uv pip install --python (Join-Path $python 'python.exe') --target (Join-Path $python 'Lib/site-packages') --require-hashes -r $requirements
& (Join-Path $python 'python.exe') -B -m scripts.deployment.windows_plan --help | Out-Null

Sign-WindowsFile (Join-Path $app 'RokoRAG.Setup.exe')
Sign-WindowsFile (Join-Path $app 'rokorag-deploy.exe')
$runtimeMetadata = Invoke-RestMethod 'https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json' -TimeoutSec 30
$runtime = $runtimeMetadata.releases | Where-Object { $_.runtime.version -eq $runtimeMetadata.'latest-runtime' } | Select-Object -First 1
$remoteFiles = @()
$remoteFiles += Get-VerifiedRuntime ($runtime.windowsdesktop.files | Where-Object { $_.rid -eq 'win-x64' -and $_.name -like '*.exe' } | Select-Object -First 1) 'Desktop'
$remoteFiles += Get-VerifiedRuntime ($runtime.'aspnetcore-runtime'.files | Where-Object { $_.rid -eq 'win-x64' -and $_.name -like '*.exe' } | Select-Object -First 1) 'AspNet'
@{ WslMinimumVersion = '3.0.5'; DotNetMinimumVersion = $runtime.runtime.version; InstallerVersion = $Version; UpgradeFrom = $UpgradeFrom; UpgradeFromId = $upgradeFromId } | ConvertTo-Json |
    Set-Content -LiteralPath (Join-Path $app 'installer-manifest.json') -Encoding utf8NoBOM
$bundle = Join-Path $output $(if ($UnsignedForTesting) { 'RokoRAG-Setup-unsigned-test.exe' } else { 'RokoRAG-Setup.exe' })
$unsigned = Join-Path $stage 'unsigned-bundle.exe'
& $Wix build -arch x64 -d "Version=$Version" -d "Stage=$machine" -out (Join-Path $stage 'Native.msi') (Join-Path $installer 'Native.wxs')
$components = Join-Path $stage 'ApplicationFiles.wxs'
Write-UserComponents $app $components
& $Wix build -arch x64 -d "Version=$Version" -out (Join-Path $stage 'Application.msi') (Join-Path $installer 'Application.wxs') $components
& $Wix msi validate (Join-Path $stage 'Native.msi')
# The application MSI is always per-user, so ICE91's per-machine warning does not apply.
& $Wix msi validate -sice ICE91 (Join-Path $stage 'Application.msi')
Sign-WindowsFile (Join-Path $stage 'Native.msi')
Sign-WindowsFile (Join-Path $stage 'Application.msi')
& $Wix build -arch x64 -ext WixToolset.Netfx.wixext -d "Version=$Version" -d "Output=$stage" -d "Bootstrapper=$bootstrapper" -d "Runtime=$($runtime.runtime.version)" @remoteFiles -out $unsigned (Join-Path $installer 'Bundle.wxs')
if (!$UnsignedForTesting) {
    $engine = Join-Path $stage 'engine.exe'
    $reattached = Join-Path $stage 'signed-engine-bundle.exe'
    & $Wix burn detach $unsigned -engine $engine
    Sign-WindowsFile $engine
    & $Wix burn reattach $unsigned -engine $engine -o $reattached
    Sign-WindowsFile $reattached
    $completed = $reattached
} else { $completed = $unsigned }

# Stage the verified bytes on the destination volume so publication is one
# replacement operation, even when the build's temporary files are on another drive.
$pending = Join-Path $output ('.rokorag-setup-' + [guid]::NewGuid().ToString('N') + '.tmp')
try {
    [IO.File]::Copy($completed, $pending)
    if ((Get-FileHash -LiteralPath $completed).Hash -ne (Get-FileHash -LiteralPath $pending).Hash) {
        throw 'The copied installer did not pass checksum verification.'
    }
    try { [IO.File]::Move($pending, $bundle, $true) }
    catch {
        $errorCode = $_.Exception.GetBaseException().HResult -band 0xffff
        if ([IO.File]::Exists($bundle) -and $errorCode -in 5,32,33) {
            throw "Could not replace $bundle. Close any running copy and retry. If it is closed, check write access to the output folder."
        }
        throw
    }
} finally { [IO.File]::Delete($pending) }
Write-Host "Built RokoRAG Setup $Version."
Write-Output $bundle
