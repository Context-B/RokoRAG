# Exercise the elevated broker's Native update and recovery protocol with local
# payloads. SCM operations are simulated so the workstation service is untouched.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../deployment/windows-installer/native-upgrade.ps1')
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('rokorag-native-upgrade-test-' + [guid]::NewGuid().ToString('N'))
$native = Join-Path $testRoot 'program/RokoRAG.Agent.Host.exe'
$nativeData = Join-Path $testRoot 'data'
$nativeRecovery = Join-Path $testRoot 'recovery'
$trusted = Join-Path $testRoot 'incoming'
$controller = [guid]::NewGuid().ToString()
$script:failCandidate = $false

function Get-ManagedNative { return @{ StartName = '.\file-reader' } }
function Assert-NativeUpdateReady($Service) { return 'test-account' }
function Stop-ManagedNative {}
function Save-NativeReleaseReceipt { $script:recordedRelease = Get-Content -LiteralPath $native }
function Set-RuntimeDirectoryAccess($Path, $Sid) {
    if ($Sid -ne 'test-account') { throw 'Update changed the service account.' }
}
function Test-RuntimeNativeRelease($Path, $Bundle) { return (Get-Content -LiteralPath $Path) -eq 'new' }
function Copy-NativeRecoveryTree($From, $To) {
    # Model robocopy /E into either a new snapshot or an existing service root.
    $null = New-Item -ItemType Directory -Path $To -Force
    Get-ChildItem -LiteralPath $From -Force | Copy-Item -Destination $To -Recurse -Force
}
function Install-NativePayload($Bundle, $Directory) {
    Set-Content -LiteralPath (Join-Path $Directory 'RokoRAG.Agent.Host.exe') -Value 'new'
    # Model a durable-state migration that must be undone on Native startup failure.
    Set-Content -LiteralPath (Join-Path $nativeData 'key-record') -Value 'new format'
}
function Start-VerifiedNative {
    if ($script:failCandidate -and (Get-Content -LiteralPath $native) -eq 'new') { throw 'Native failed to start.' }
    return @{ controllers = @(@{ active = $true; id = $controller }) }
}

try {
    New-Item -ItemType Directory -Path (Split-Path -Parent $native), $nativeData, $nativeRecovery | Out-Null
    $key = Join-Path $nativeData 'key-record'
    Set-Content -LiteralPath $native -Value 'old'
    Set-Content -LiteralPath $key -Value 'existing key record'

    # A signed successor can replace its program files while retaining the
    # controller and a copy of the previous service state.
    $success = [guid]::NewGuid()
    $result = Invoke-NativeUpgrade $success
    if ($recordedRelease -ne 'new' -or (Get-Content -LiteralPath $native) -ne 'new' -or (Get-ActiveController $result) -ne $controller) {
        throw 'Native did not switch releases with its existing controller.'
    }
    $savedKey = Join-Path (Get-RecoveryPath $success) 'data/key-record'
    Set-Content -LiteralPath $savedKey -Value 'damaged'
    try {
        $null = Restore-NativeUpgrade $success
        throw 'Accepted a damaged Native snapshot.'
    } catch {
        if ($_.Exception.Message -notlike 'Native rollback snapshot verification failed*') { throw }
    }
    if ((Get-Content -LiteralPath $native) -ne 'new') { throw 'Discarded candidate before verifying the snapshot.' }
    Set-Content -LiteralPath $savedKey -Value 'existing key record'
    $null = Restore-NativeUpgrade $success
    if ($recordedRelease -ne 'old' -or (Get-Content -LiteralPath $native) -ne 'old' -or (Get-Content -LiteralPath $key) -ne 'existing key record') {
        throw 'Recovery did not restore the original executable and durable state.'
    }

    # An attempted replacement can fail after writing the new data format.
    # The broker must recover from the saved copy even on a later invocation.
    $failed = [guid]::NewGuid()
    $script:failCandidate = $true
    try {
        $null = Invoke-NativeUpgrade $failed
        throw 'Expected the candidate startup to fail.'
    } catch {
        if ($_.Exception.Message -ne 'Native failed to start.') { throw }
    }
    $result = Restore-NativeUpgrade $failed
    if ((Get-Content -LiteralPath $native) -ne 'old' -or (Get-Content -LiteralPath $key) -ne 'existing key record' -or
        (Get-ActiveController $result) -ne $controller) {
        throw 'Failed startup did not preserve the original files and controller.'
    }
    Write-Host 'Native update, interrupted recovery, and failed startup checks passed.'
} finally {
    if (Test-Path -LiteralPath $testRoot) {
        $actual = (Resolve-Path -LiteralPath $testRoot).ProviderPath
        if ($actual -ne $testRoot -or (Split-Path -Parent $actual) -ne [IO.Path]::GetTempPath().TrimEnd('\')) { throw 'Unexpected test directory.' }
        Remove-Item -LiteralPath $actual -Recurse -Force
    }
}
