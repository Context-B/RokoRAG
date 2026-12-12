# Extract the public reader from a reviewed Setup release into a fresh local directory.
# WiX reads both containers as files without executing installer actions.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Installer,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$Sha256,
    [Parameter(Mandatory)][ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version,
    [Parameter(Mandatory)][string]$Destination,
    [string]$Wix = 'wix'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$file = Get-Item -LiteralPath $Installer
if ($file.Name -cne "RokoRAG-Setup-$Version.exe") { throw 'Expected the signed installer filename for this version.' }
if ((Get-FileHash -LiteralPath $file.FullName).Hash -ne $Sha256) { throw 'Installer checksum mismatch.' }
if ((Get-AuthenticodeSignature -LiteralPath $file.FullName).Status -ne 'Valid') { throw 'Invalid installer signature.' }
if (Test-Path -LiteralPath $Destination) { throw 'Choose a fresh extraction destination.' }
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$work = Join-Path $tempRoot ('rr-help-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
try {
    # Supplying the BA directory lets WiX resolve embedded payload names from the manifest.
    & $Wix burn extract $file.FullName -o "$work/media" -oba "$work/ba"
    $msi = Get-Item -LiteralPath "$work/media/WixAttachedContainer/Application.msi"
    & $Wix msi decompile $msi.FullName -o "$work/package.wxs" -x "$work/extracted"
    [xml]$package = Get-Content -LiteralPath "$work/package.wxs" -Raw
    $ns = [Xml.XmlNamespaceManager]::new($package.NameTable)
    $ns.AddNamespace('w', $package.DocumentElement.NamespaceURI)
    $programs = $package.SelectSingleNode("//w:Directory[@Id='AppPrograms']", $ns)
    $metadata = $programs.SelectSingleNode("w:Component/w:File[@Name='installer-manifest.json']", $ns)
    $manifest = Get-Content -Raw -LiteralPath "$work/extracted/File/$($metadata.Id)" | ConvertFrom-Json
    if ($manifest.InstallerVersion -cne $Version) { throw 'Embedded installer version mismatch.' }
    if ($manifest.HelpMode -and $manifest.HelpMode -ne 'full') { throw 'This installer excludes the public guide.' }
    $files = $programs.SelectNodes("w:Directory[@Name='help']/w:Component/w:File", $ns)
    if (!$files.Count) { throw 'Embedded guide missing.' }
    $stage = New-Item -ItemType Directory -Path "$work/guide"
    foreach ($entry in $files) {
        $name = $entry.GetAttribute('Name')
        if ($name -notmatch '^[a-z0-9-]+\.(html|json|css|js|jpg|webp|png)$') { throw "Unexpected Help filename: $name" }
        Copy-Item -LiteralPath "$work/extracted/File/$($entry.Id)" -Destination (Join-Path $stage.FullName $name)
    }
    Copy-Item -LiteralPath $stage.FullName -Destination $Destination -Recurse
} finally {
    $resolved = (Resolve-Path -LiteralPath $work).ProviderPath
    if ([IO.Path]::GetDirectoryName($resolved) -eq $tempRoot -and [IO.Path]::GetFileName($resolved) -match '^rr-help-[a-f0-9]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
