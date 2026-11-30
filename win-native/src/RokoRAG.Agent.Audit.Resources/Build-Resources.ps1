param([Parameter(Mandatory)][string]$OutputDirectory,
    [Parameter(Mandatory)][version]$FileVersion,
    [Parameter(Mandatory)][ValidatePattern('^[0-9A-Za-z.+-]+$')][string]$ProductVersion,
    [string]$Manifest = '')
$ErrorActionPreference = 'Stop'
if (-not $Manifest) { $Manifest = Join-Path $PSScriptRoot 'RokoRAG.Audit.man' }
$sdk = Get-ChildItem "${env:ProgramFiles(x86)}/Windows Kits/10/bin" -Directory |
    Sort-Object Name -Descending | Where-Object { Test-Path (Join-Path $_.FullName 'x64/mc.exe') } | Select-Object -First 1
if (-not $sdk) { throw 'Native audit resources require the Windows 10/11 SDK (mc.exe and rc.exe).' }
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
Push-Location $OutputDirectory
try {
    & (Join-Path $sdk.FullName 'x64/mc.exe') -um -h . -r . $manifest
    if ($LASTEXITCODE) { throw 'Audit message compiler failed.' }
    # Supplying Win32Resource replaces the SDK's default VERSIONINFO. Include
    # it alongside the message table so MSI and Explorer see the same build.
    $numeric = $FileVersion.ToString().Replace('.', ',')
    @"
#include "RokoRAG.Audit.rc"
1 VERSIONINFO
FILEVERSION $numeric
PRODUCTVERSION $numeric
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904B0"
        BEGIN
            VALUE "FileVersion", "$FileVersion\0"
            VALUE "ProductVersion", "$ProductVersion\0"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x0409, 1200
    END
END
"@ | Set-Content -LiteralPath 'VersionedAudit.rc' -Encoding Ascii
    & (Join-Path $sdk.FullName 'x64/rc.exe') /nologo /fo RokoRAG.Audit.res VersionedAudit.rc
    if ($LASTEXITCODE) { throw 'Audit resource compiler failed.' }
} finally { Pop-Location }
