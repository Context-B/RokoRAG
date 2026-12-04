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
    if ($events.Contains('service') -and $scenario -ne 'service remains') { return }
    return @{State='Running';Description='RokoRAG native storage and credential service';PathName=('"'+(Join-Path $env:ProgramFiles 'RokoRAG\Native\RokoRAG.Agent.Host.exe')+'"')}
}
function Test-Path { param($LiteralPath)
    return (($scenario -eq '0.2.55 orphan' -and $LiteralPath.EndsWith('.release-bundle')) -or
        ($scenario -eq 'binaries remain' -and $LiteralPath.EndsWith('\Native')) -or
        ($scenario -eq 'other profile' -and $LiteralPath.EndsWith('deployment.json')))
}
function Find-PackagedNativeClient { 'packaged.exe' }
function Get-FileHash { param($LiteralPath)
    @{Hash=if ($scenario -eq 'different binary') { $LiteralPath } else { 'identical' }}
}
function Read-PackagedNativeTrust {
    if ($scenario -eq 'unavailable') { return }
    if ($scenario -in 'unpaired','provisioned') { return @{controllers=@()} }
    $id = if ($scenario -eq 'different pairing') { [guid]::NewGuid() } else { $owner }
    return @{controllers=@(@{active=$true;id=$id})}
}
function Get-ItemProperty { if ($scenario -eq 'provisioned') { return @{RokoRAGProvisioner='WSLC'} }; return @{} }
function Get-NetFirewallRule {
    if (($scenario -eq '0.2.55 orphan' -and !$events.Contains('service')) -or $scenario -eq 'rule remains') {
        [pscustomobject]@{Group='RokoRAG installer - Native';Description='RokoRAG installer: remote Docker'}
    }
}
function Get-ScheduledTask { if ($scenario -eq 'task remains') { [pscustomobject]@{TaskName='RokoRAG Native WSL Firewall'} } }
function Uninstall-NativeApplication { param($ProgramRoot,[switch]$Confirmed)
    if (!$Confirmed) { throw 'Expected explicit uninstall.' }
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
    @('last account',0), @('0.2.50 orphan',0), @('second account',20), @('other profile',34),
    @('0.2.55 orphan',0), @('different binary',22), @('unavailable',23), @('unpaired',24),
    @('provisioned',0), @('different pairing',25), @('msi remains',28),
    @('service remains',30), @('binaries remain',31), @('rule remains',32), @('task remains',33),
    @('secret failure',35), @('state failure',36)
)) {
    $scenario,$expected = $case
    $events.Clear()
    $result = Remove-LastNative $sid $owner
    if ($result -ne $expected -or ($result -eq 0 -and ($events -join ',') -ne 'service,msi') -or
        ($result -in (20,22,23,24,25,26,34) -and $events.Count) -or ($result -in (30..33) -and $events.Contains('msi'))) {
        throw "Unexpected result for $scenario ($result, $events)."
    }
}
Write-Output 'Verified last-consumer and orphan cleanup, shared installations, and retention on uncertain ownership.'
