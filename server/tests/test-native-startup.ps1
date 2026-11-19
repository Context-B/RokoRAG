#requires -version 5.1
# Simulate Native Agent startup and listener ownership to verify that setup checks
# the intended process and release.
$ErrorActionPreference = 'Stop'
$tokens = $null; $parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot '../scripts/setup/start-native.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$helper = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Start-BundledNative'
}, $true)
. ([scriptblock]::Create($helper.Extent.Text))
function Get-NativeProductVersion { return $script:reportedVersion }
function Get-CimInstance { return @() }
function Get-NetTCPConnection {
    if ($script:launched) { return [pscustomobject]@{OwningProcess=123;LocalAddress='127.0.0.1'} }
}
function Start-Process {
    param($FilePath,$WorkingDirectory,$WindowStyle,[switch]$PassThru,$RedirectStandardOutput,$RedirectStandardError)
    if ($WindowStyle -ne 'Hidden') { throw 'Native startup must not open a console window.' }
    if (-not $RedirectStandardError) { throw 'Missing startup log.' }
    $script:launched = $true
    return [pscustomobject]@{Id=123;HasExited=$false}
}
$root = Join-Path ([IO.Path]::GetTempPath()) ('native-start-test-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $root 'native/win-x64') -Force | Out-Null
try {
    $app = Join-Path $root 'native/win-x64/RokoRAG.Agent.Host.exe'
    'fixture' | Set-Content $app
    $manifest = @{ compatibility=@{nativeRelease='dev-1'};files=@{'native/win-x64/RokoRAG.Agent.Host.exe'=(Get-FileHash $app).Hash} }
    $manifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $root 'release-manifest.json')
    $script:reportedVersion = 'dev-1'; $script:launched = $false
    $result = Start-BundledNative $root $app
    if (-not $script:launched -or $result -ne $app) { throw 'Native was not started and returned correctly.' }
    $script:reportedVersion = 'old'; $script:launched = $false
    $failed = $false
    try { Start-BundledNative $root $app } catch { $failed = $_.Exception.Message -match 'incompatible' }
    if (-not $failed -or $script:launched) { throw 'An incompatible Native version was started.' }
    $script:reportedVersion = 'dev-1'
    'tampered' | Set-Content $app
    $failed = $false
    try { Start-BundledNative $root $app } catch { $failed = $_.Exception.Message -match 'does not match' }
    if (-not $failed -or $script:launched) { throw 'Changed Native files were started.' }
    Write-Host 'Native startup, version and integrity tests passed (mock process).'
} finally {
    $resolved = [IO.Path]::GetFullPath($root)
    if ($resolved.StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath())) -and
        [IO.Path]::GetFileName($resolved).StartsWith('native-start-test-')) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
