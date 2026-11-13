param([Parameter(Mandatory)][string]$OutputDirectory,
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
    & (Join-Path $sdk.FullName 'x64/rc.exe') /nologo /fo RokoRAG.Audit.res RokoRAG.Audit.rc
    if ($LASTEXITCODE) { throw 'Audit resource compiler failed.' }
} finally { Pop-Location }
