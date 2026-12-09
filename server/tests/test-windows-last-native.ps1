# Model the Windows Installer catalogue, service trust and external consumers.
# All service, registry and MSI operations here are fixtures.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../deployment/windows-bootstrapper/NativeConsumers.ps1')
$owner = [guid]::NewGuid()
$sid = 'S-1-5-21-1-2-3-1000'
$code = '{2EF353F0-4164-4CAD-86BF-DC5BC7BAD6F2}'
$events = [Collections.Generic.List[string]]::new()
$catalog = [pscustomobject]@{}
$catalog | Add-Member ScriptMethod ProductsEx { param($product,$user,$context)
    if ($context -eq 4 -and $product -eq $code) { return 'machine registration' }
    if ($user -ne 'S-1-1-0' -or $context -ne 3) { throw 'Expected per-user packages across all accounts.' }
    if ($scenario -eq 'second account') {
        $product = [pscustomobject]@{}
        $product | Add-Member ScriptMethod InstallProperty { param($property)
            if ($property -ne 'ProductName') { throw 'Installed-only property unavailable on advertised records.' }
            'RokoRAG Windows application'
        }
        return $product
    }
}
$catalog | Add-Member ScriptMethod RelatedProducts { param($family)
    if ($family -ne '{705130C3-394C-4F44-A3E3-027B6A4A322B}') { throw 'Wrong product family.' }
    if (!$events.Contains('msi') -or $scenario -eq 'msi remains') { return $code }
}
$catalog | Add-Member ScriptMethod ProductInfo { 'RokoRAG Native setup components' }
function New-Object { param($ComObject) if ($ComObject -ne 'WindowsInstaller.Installer') { throw 'Unexpected COM object.' }; $catalog }
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_UserProfile') { return @{SID='other';LocalPath='C:\fixture\other'} }
    if ($scenario -in 'missing executable','missing proof') { return }
    if ($events.Contains('service') -and $scenario -ne 'service remains') { return }
    return @{State=$(if ($scenario -eq 'stopped retry' -or ($scenario -in 'stopped owned','stopped shared' -and !$script:started)) {'Stopped'} else {'Running'});Description='RokoRAG native storage and credential service';PathName=('"'+(Join-Path $env:ProgramFiles 'RokoRAG\Native\RokoRAG.Agent.Host.exe')+'"')}
}
function Start-Service { $script:started = $true }
function Stop-Service { $script:started = $false }
function Test-Path { param($LiteralPath)
    return (($scenario -eq '0.2.55 orphan' -and $LiteralPath.EndsWith('.release-bundle')) -or
        ($scenario -in 'missing executable','missing proof' -and !$events.Contains('service') -and $LiteralPath.EndsWith('\Native')) -or
        ($scenario -in 'stopped owned','stopped shared' -and $LiteralPath.EndsWith('Host.exe')) -or
        ($scenario -eq 'binaries remain' -and $LiteralPath.EndsWith('\Native')) -or
        ($scenario -eq 'other profile' -and $LiteralPath.EndsWith('deployment.json')))
}
function Find-PackagedNativeClient { 'packaged.exe' }
function Get-Item { @{Attributes=[IO.FileAttributes]::Normal} }
function Get-AuthenticodeSignature { @{Status='Valid';SignerCertificate=@{Subject='fixture publisher'}} }
function Get-FileHash { param($LiteralPath)
    @{Hash=if ($scenario -in 'different binary','legacy publisher','recorded release') { $LiteralPath } else { 'identical' }}
}
function Read-PackagedNativeTrust {
    if ($scenario -eq 'unavailable') { return }
    if ($scenario -in 'unpaired','provisioned') { return @{controllers=@()} }
    $id = if ($scenario -in 'different pairing','stopped shared') { [guid]::NewGuid() } else { $owner }
    return @{controllers=@(@{active=$true;id=$id})}
}
function Get-ItemProperty {
    if ($scenario -in 'stopped retry','missing executable') { return @{RemovalController=$owner.ToString('D');RemovalInstance=$owner;RemovalHash='identical'} }
    if ($scenario -eq 'recorded release') { return @{RokoRAGProvisioner='WSLC';RokoRAGReleaseSha256=(Join-Path $env:ProgramFiles 'RokoRAG\Native\RokoRAG.Agent.Host.exe')} }
    if ($scenario -in 'provisioned','legacy publisher','stopped owned','stopped shared') { return @{RokoRAGProvisioner='WSLC'} }
    return @{}
}
function Get-NetFirewallRule {
    if (($scenario -eq '0.2.55 orphan' -and !$events.Contains('service')) -or $scenario -eq 'rule remains') {
        [pscustomobject]@{Group='RokoRAG installer - Native';Description='RokoRAG installer: remote Docker'}
    }
}
function Get-ScheduledTask { if ($scenario -eq 'task remains') { [pscustomobject]@{TaskName='RokoRAG Native WSL Firewall'} } }
function Uninstall-NativeApplication { param($ProgramRoot,[switch]$Confirmed,[switch]$StopUnresponsiveService)
    if (!$Confirmed -or !$StopUnresponsiveService) { throw 'Expected explicit last-consumer uninstall.' }
    $events.Add('service')
}
function Start-NativeDataRemoval { if ($scenario -eq 'secret failure') { throw 'Key removal failed' } }
function Complete-NativeDataRemoval { if ($scenario -eq 'state failure') { throw 'Data removal failed' } }
function Start-Process { param($FilePath,$ArgumentList,[switch]$Wait,[switch]$PassThru,$WindowStyle)
    if ($ArgumentList -ne "/x $code /qn /norestart" -or !$FilePath.EndsWith('\msiexec.exe')) { throw 'Incorrect MSI target.' }
    $events.Add('msi')
    return @{ExitCode=0}
}
foreach ($case in @(
    @('last account',0), @('legacy publisher',0), @('recorded release',0), @('stopped retry',0),
    @('stopped owned',0), @('stopped shared',25), @('missing executable',0), @('missing proof',22),
    @('0.2.50 orphan',0), @('second account',20), @('other profile',34),
    @('0.2.55 orphan',0), @('different binary',22), @('unavailable',23), @('unpaired',24),
    @('provisioned',0), @('different pairing',25), @('msi remains',28),
    @('service remains',30), @('binaries remain',31), @('rule remains',32), @('task remains',33),
    @('secret failure',35), @('state failure',36)
)) {
    $scenario,$expected = $case
    $script:started = $false
    $events.Clear()
    $result = Remove-LastNative $sid $owner
    if ($scenario -eq 'stopped shared' -and $script:started) { throw 'Shared service was left running.' }
    if ($result -ne $expected -or ($result -eq 0 -and ($events -join ',') -ne 'service,msi') -or
        ($result -in (20,22,23,24,25,26,34) -and $events.Count) -or ($result -in (30..33) -and $events.Contains('msi'))) {
        throw "Unexpected result for $scenario ($result, $events)."
    }
}
Write-Output 'Verified last-consumer and orphan cleanup, shared installations, and retention on uncertain ownership.'

# Historical agents may lack the credential-removal RPC. The service and MSI
# must still go, with an explicit diagnostic about the former service account.
$scenario = 'secret failure'
$events.Clear()
if ((Remove-LastNative $sid $owner -Purge) -ne 37 -or ($events -join ',') -ne 'service,msi') {
    throw 'Legacy credential failure blocked purge or was reported as verified.'
}
$scenario = 'different pairing'
$events.Clear()
if ((Remove-LastNative $sid $owner -Purge) -ne 0 -or ($events -join ',') -ne 'service,msi') {
    throw 'A stale pairing blocked explicit machine removal.'
}

# Exercise the actual stop routine with pinned-process and SCM stand-ins. A
# service PID changing during its stop deadline must never redirect the kill.
. (Join-Path $PSScriptRoot '../scripts/setup/uninstall-native.ps1')
$agent = 'C:\fixture\Native\RokoRAG.Agent.Host.exe'
$service = @{PathName='"' + $agent + '"';ProcessId=123}
function Get-Process { $fixtureProcess }
function Get-Service { $fixtureController }
function Get-CimInstance { @{PathName=$service.PathName;ProcessId=$(if ($mode -eq 'replaced') {456} else {123})} }
foreach ($mode in 'normal','timeout','replaced') {
    $fixtureProcess = [pscustomobject]@{Id=123;Handle=1;HasExited=$false;MainModule=@{FileName=$agent}}
    $fixtureProcess | Add-Member ScriptMethod Kill { $events.Add('kill'); $this.HasExited=$true }
    $fixtureProcess | Add-Member ScriptMethod WaitForExit { param($timeout) $this.HasExited }
    $fixtureProcess | Add-Member ScriptMethod Dispose {}
    $fixtureController = [pscustomobject]@{Status='Running'}
    $fixtureController | Add-Member ScriptMethod Stop { $events.Add('stop'); if ($mode -eq 'normal') { $fixtureProcess.HasExited=$true } }
    $fixtureController | Add-Member ScriptMethod WaitForStatus {
        param($state,$timeout)
        if (!$fixtureProcess.HasExited) { throw [System.ServiceProcess.TimeoutException]::new() }
    }
    $fixtureController | Add-Member ScriptMethod Dispose {}
    $events.Clear()
    try {
        Stop-LastNativeService $service $agent
        if ($mode -eq 'replaced') { throw 'Unexpected success for changed process.' }
    } catch {
        if ($mode -ne 'replaced' -or $_.Exception.Message -notlike '*identity changed*') { throw }
    }
    if (!$events.Contains('stop') -or $events.Contains('kill') -ne ($mode -eq 'timeout')) {
        throw "Incorrect shutdown for $mode ($events)."
    }
}
Write-Output 'Verified graceful shutdown, timeout fallback and refusal to kill a changed process.'
