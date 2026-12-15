# Exercise the compiled bootstrapper against every WiX relation and resume type.
# Run without installing packages or asking Burn to change a live deployment.
param([Parameter(Mandatory)][string]$Bootstrapper)
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path $Bootstrapper).Path)
$type = $assembly.GetType('RokoRAG.Bootstrap.Bootstrapper', $true)
$guard = $type.GetMethod('CanClean', [Reflection.BindingFlags]'Static,NonPublic')
$orphan = $type.GetMethod('CanOfferNativeRecovery', [Reflection.BindingFlags]'Static,NonPublic')
$freshInstall = $type.GetMethod('CanRecoverBeforeInstall', [Reflection.BindingFlags]'Static,NonPublic')
$relation, $resume, $action = $guard.GetParameters()[1..3].ParameterType
$count = 0
foreach ($kind in [Enum]::GetValues($relation)) {
    foreach ($continuation in [Enum]::GetValues($resume)) {
        foreach ($launch in [Enum]::GetValues($action)) {
            $fresh = $kind.ToString() -eq 'None' -and $continuation.ToString() -in 'Arp','None' -and $launch.ToString() -in 'Install','Modify'
            foreach ($registered in @($true,$false)) {
                $argsForRecovery = @($true,$registered,$kind,$continuation,$false,$launch)
                if ($orphan.Invoke($null,$argsForRecovery) -ne ($fresh -and !$registered)) { throw 'Unexpected Native recovery action.' }
                $argsForRecovery[4] = $true
                if ($orphan.Invoke($null,$argsForRecovery)) { throw 'Passthrough launched Native recovery.' }
                $inputs = @($false,$false,$registered,$kind,$continuation,$false,$launch,[Enum]::Parse($action,'Install'))
                if ($freshInstall.Invoke($null,$inputs) -ne ($fresh -and !$registered)) { throw 'Unexpected install cleanup.' }
                foreach ($index in 0,1,5) {
                    $inputs[$index] = $true
                    if ($freshInstall.Invoke($null,$inputs)) { throw 'Related, resumed, or passthrough install cleaned Native.' }
                    $inputs[$index] = $false
                }
                $inputs[7] = [Enum]::Parse($action,'Repair')
                if ($freshInstall.Invoke($null,$inputs)) { throw 'Repair cleaned Native.' }
            }
        }
        foreach ($case in @(
            @('Uninstall','Uninstall',$false,$true),
            @('Modify','Uninstall',$true,$true),
            @('Install','Uninstall',$true,$true),
            @('Install','Uninstall',$false,$false),
            @('Install','Install',$false,$false),
            @('Repair','Repair',$false,$false),
            @('Repair','Uninstall',$true,$false)
        )) {
            foreach ($registered in @($true,$false)) {
                $expected = $registered -and $kind.ToString() -eq 'None' -and $continuation.ToString() -in 'None','Arp' -and $case[3]
                $arguments = @($registered, $kind, $continuation, [Enum]::Parse($action,$case[0]), [Enum]::Parse($action,$case[1]), $case[2])
                if ($guard.Invoke($null, ($arguments + $false)) -ne $expected -or $guard.Invoke($null, ($arguments + $true))) {
                    throw "Incorrect uninstall authorization for $kind, $continuation, $case, registered=$registered."
                }
                $count += 2
            }
        }
    }
}
Write-Output "Verified $count Windows Installer uninstall-intent cases."

# Burn's package phase can succeed while the independent Native cleanup fails.
# The final dialog and process status must reflect the remaining component.
$outcome = $assembly.GetType('RokoRAG.Bootstrap.NativeCleanup', $true).GetMethod(
    'Outcome', [Reflection.BindingFlags]'Static,NonPublic')
foreach ($code in 22,23,24,26,27,28,29,30,31,32,33,34) {
    $actual = $outcome.Invoke($null,@($code))
    if ($actual.Item1 -eq 0 -or $actual.Item2 -notlike 'Uninstall incomplete*') {
        throw "Native cleanup $code reported a successful or ambiguous removal."
    }
}
if ($outcome.Invoke($null,@(3010)).Item1 -ne 3010) { throw 'Pending reboot reported as completed.' }
Write-Output 'Verified incomplete cleanup and pending-reboot reporting.'

# A sparse, deliberately invalid VHDX models an installation larger than the volume.
# Uninstall must unlink it without asking WSLC to mount or enumerate its contents.
$removal = $assembly.GetType('RokoRAG.Bootstrap.MachineRemoval',$true)
$static = [Reflection.BindingFlags]'Static,NonPublic'
$discover = $removal.GetMethod('DiscoverDisks',$static)
$verify = $removal.GetMethod('VerifyReleased',$static)
$removeFiles = $removal.GetMethod('RemoveFiles',$static)
foreach ($registered in $true,$false) {
    $fixture = [IO.Directory]::CreateDirectory((Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid()))).FullName
    try {
        $vendor = Join-Path $fixture 'RokoRAG'
        $state = [IO.Directory]::CreateDirectory((Join-Path $vendor 'deployments\rokorag')).FullName
        $root = [IO.Directory]::CreateDirectory((Join-Path $vendor 'setup')).FullName
        $diskDir = [IO.Directory]::CreateDirectory((Join-Path $fixture 'custom\rokorag')).FullName
        $record = Join-Path $state 'storage.txt'
        [IO.File]::WriteAllText($record,$diskDir)
        [IO.File]::WriteAllText((Join-Path $root 'update.json'),'interrupted')
        $disk = Join-Path $diskDir 'storage.vhdx'
        [IO.File]::WriteAllText($disk,'invalid disk')
        & fsutil sparse setflag $disk | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not create sparse disk fixture.' }
        $stream = [IO.File]::OpenWrite($disk)
        try { $stream.SetLength(([IO.DriveInfo]::new([IO.Path]::GetPathRoot($disk))).AvailableFreeSpace + 1GB) } finally { $stream.Dispose() }
        $id = [guid]::NewGuid().ToString('N')
        $snapshot = [IO.Directory]::CreateDirectory((Join-Path $root "recovery\$id\state")).FullName
        [IO.File]::WriteAllText((Join-Path $snapshot 'storage.txt'),$diskDir)
        $recovery = [IO.Directory]::CreateDirectory((Join-Path $fixture "custom\.rokorag-recovery-$id")).FullName
        $locked = Join-Path $recovery 'storage.vhdx'
        [IO.File]::WriteAllText($locked,'locked')
        $exports = [IO.Directory]::CreateDirectory((Join-Path $state 'backup-exports')).FullName
        $export = Join-Path $exports 'export.age'
        [IO.File]::WriteAllText($export,'backup')
        $original = Join-Path $fixture 'custom\original.txt'
        [IO.File]::WriteAllText($original,'original')
        $registeredDisk = if ($registered) { [string]$diskDir } else { $null }
        $chooseDisk = [Func[string]]{ [string]$diskDir }
        $otherStorage = Join-Path $fixture 'unrelated'
        $profile = Join-Path $root 'deployment.json'
        [IO.File]::WriteAllText($profile,(@{stack='rokorag';wsl_containers=@{storage_path=$otherStorage}} | ConvertTo-Json))
        try { $discover.Invoke($null,@([string]$vendor,$registeredDisk,[string[]]@(),$chooseDisk)); throw 'Accepted conflicting locations.' }
        catch { if (!$_.Exception.ToString().Contains($diskDir) -or !$_.Exception.ToString().Contains($otherStorage)) { throw } }
        [IO.File]::Delete($profile)
        $disks = $discover.Invoke($null,@([string]$vendor,$registeredDisk,[string[]]@(),$chooseDisk))
        if ($disks -notcontains $diskDir -or $disks -notcontains $recovery) { throw 'Discovery lost an owned disk.' }
        $lease = [IO.File]::OpenRead($locked)
        try {
            try { $verify.Invoke($null,@([string]$root,$disks)); throw 'Expected a sharing violation.' }
            catch { if ($_.Exception.ToString() -notlike "*$locked*") { throw } }
            if (!(Test-Path $disk) -or !(Test-Path $record)) { throw 'A locked disk must preserve retry state.' }
        } finally { $lease.Dispose() }
        $verify.Invoke($null,@([string]$root,$disks))
        $removeFiles.Invoke($null,@([string]$vendor,$disks,$false))
        if ((Test-Path $disk) -or (Test-Path $locked) -or (Test-Path $record) -or !(Test-Path $export)) { throw 'Retry failed.' }
        # After profile cleanup the protected receipt still identifies every disk for a package-phase retry.
        $retried = $discover.Invoke($null,@([string]$vendor,[string]$diskDir,$disks,$null))
        if (Compare-Object $disks $retried) { throw 'Retry lost previously verified disk targets.' }
        $removeFiles.Invoke($null,@([string]$vendor,$disks,$true))
        if ((Test-Path $export) -or !(Test-Path $original)) { throw 'Backup selection affected the wrong files.' }
        $missing = 68..90 | ForEach-Object { [char]$_ + ':\' } |
            Where-Object { ![IO.DriveInfo]::new($_).IsReady } | Select-Object -First 1
        if ($missing) {
            [void][IO.Directory]::CreateDirectory($state)
            $offlineDisk = [IO.Path]::Combine($missing,'rokorag')
            [IO.File]::WriteAllText($record,$offlineDisk)
            try { $discover.Invoke($null,@([string]$vendor,$registeredDisk,[string[]]@(),$chooseDisk)); throw 'Offline storage reported as removed.' }
            catch { if (!$_.Exception.ToString().Contains($offlineDisk)) { throw } }
            if (!(Test-Path $record)) { throw 'Offline drive lost its retry record.' }
        }
    } finally {
        $resolved = (Resolve-Path -LiteralPath $fixture).Path
        if ([IO.Path]::GetDirectoryName($resolved) -ne [IO.Path]::GetTempPath().TrimEnd('\')) { throw "Unexpected fixture location: $resolved" }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
Write-Output 'Verified registered and legacy discovery, low-space purge, interrupted update, missing launcher, locked-disk retry and both backup choices.'

# Exercise the same handle-based deletion used by the elevated cross-account helper.
$owned = $assembly.GetType('RokoRAG.Bootstrap.OwnedRemoval',$true).GetMethod('Delete',[Reflection.BindingFlags]'Static,NonPublic')
$fixture = [IO.Directory]::CreateDirectory((Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N')))).FullName
try {
    $state = Join-Path $fixture 'state'
    $exports = [IO.Directory]::CreateDirectory((Join-Path $state 'backup-exports')).FullName
    $backup = Join-Path $exports 'test.age'
    $index = Join-Path $state 'index'
    [IO.File]::WriteAllText($index,'index')
    [IO.File]::WriteAllText($backup,'backup')
    $owned.Invoke($null,@([string]$state,$true,[string]$exports))
    if ((Test-Path $index) -or !(Test-Path $backup)) { throw 'Incorrect export retention.' }
    $documents = [IO.Directory]::CreateDirectory((Join-Path $fixture 'documents')).FullName
    $document = Join-Path $documents 'original'
    [IO.File]::WriteAllText($document,'keep')
    $link = Join-Path $state 'link'
    New-Item -ItemType Junction -Path $link -Target $documents | Out-Null
    try {
        try { $owned.Invoke($null,@([string]$link,$true,$null)); throw 'Accepted a junction.' }
        catch { if ($_.Exception.ToString() -notlike '*Linked uninstall target*') { throw } }
        if (!(Test-Path $document)) { throw 'Original document removed.' }
    } finally { [IO.Directory]::Delete($link) }
    $lease = [IO.File]::OpenRead($backup)
    try {
        try { $owned.Invoke($null,@([string]$state,$true,$null)); throw 'Accepted a locked file.' }
        catch { if ($_.Exception.ToString() -notlike '*Cannot open*') { throw } }
    } finally { $lease.Dispose() }
    $owned.Invoke($null,@([string]$state,$true,$null))
    if (Test-Path $state) { throw 'Retry left deployment files.' }
} finally {
    if ([IO.Path]::GetDirectoryName($fixture) -ne [IO.Path]::GetTempPath().TrimEnd('\')) { throw 'Unexpected fixture path.' }
    [IO.Directory]::Delete($fixture,$true)
}
Write-Output 'Verified machine removal preserves exports, rejects junctions, and retries locked files.'

# Use an isolated surrogate for the recorded owner's hive. The caller's real
# RunOnce and certificate stores are never opened by this fixture.
$fixtureKey = 'Software\RokoRAG-test-' + [guid]::NewGuid().ToString('N')
$fixtureHive = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($fixtureKey)
try {
    $mount = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value + '\' + $fixtureKey
    $fakeVendor = 'C:\RokoRAG-uninstall-fixture'
    $run = $fixtureHive.CreateSubKey('Software\Microsoft\Windows\CurrentVersion\RunOnce')
    $settings = $fixtureHive.CreateSubKey('Software\Context B\RokoRAG')
    $certs = $fixtureHive.CreateSubKey('Software\Microsoft\SystemCertificates\Root\Certificates')
    try {
        $ownedThumb = '1' * 40
        $otherThumb = '2' * 40
        $certs.CreateSubKey($ownedThumb).Dispose()
        $certs.CreateSubKey($otherThumb).Dispose()
        $run.SetValue('RokoRAGSetup','"' + $fakeVendor + '\Programs\RokoRAG.Setup.exe"')
        $run.SetValue('Unrelated','untouched')
        $settings.SetValue('PendingWslRestart', ([guid]::NewGuid().ToString() + ' --resume-prerequisites'))
        $settings.SetValue('Unrelated','untouched')
        $removeEntries = $assembly.GetType('RokoRAG.Bootstrap.OwnerIntegration',$true).GetMethod('RemoveEntries',[Reflection.BindingFlags]'Static,NonPublic')
        $removeEntries.Invoke($null,@($mount,$fakeVendor,[string[]]@($ownedThumb)))
        if ($run.GetValue('RokoRAGSetup') -or $run.GetValue('Unrelated') -ne 'untouched' -or
            $settings.GetValue('PendingWslRestart') -or $settings.GetValue('Unrelated') -ne 'untouched' -or
            $certs.GetSubKeyNames() -contains $ownedThumb -or $certs.GetSubKeyNames() -notcontains $otherThumb) {
            throw 'Cleanup did not respect the recorded owner and certificate selection.'
        }
    } finally { $run.Dispose(); $settings.Dispose(); $certs.Dispose() }
} finally {
    $fixtureHive.Dispose()
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($fixtureKey)
}
Write-Output 'Verified owner-hive cleanup preserves unrelated sign-in entries and certificates.'

# Simulate an administrator who did not install the product. A different active
# pairing must stop removal before any service, credential, or package mutation.
& {
    . (Join-Path $PSScriptRoot '../deployment/windows-bootstrapper/NativeConsumers.ps1')
    $ownerSid = 'S-1-5-21-11-22-33-1001'
    $adminSid = 'S-1-5-21-11-22-33-1002'
    $registeredController = [guid]::NewGuid()
    $receipt = @{ AccountSid=$ownerSid; Controller=$registeredController.ToString(); Cleaned=0 }
    function New-Object { param($ComObject) return @{} }
    function Get-ItemProperty { param($LiteralPath,$ErrorAction) return $receipt }
    function Get-NativeConsumerDisposition($Installer,$DepartingSid,$Controller,$ProgramRoot) {
        if ($DepartingSid -ne $ownerSid -or $Controller -ne $registeredController) { throw 'Inspected the wrong deployment.' }
        return 25
    }
    if ((Remove-LastNative $adminSid ([guid]::Empty) -Purge) -ne 20) { throw 'Native cleanup preceded deployment cleanup.' }
    $receipt.Cleaned = 1
    if ((Remove-LastNative $adminSid ([guid]::Empty) -Purge) -ne 24) { throw 'A foreign active pairing allowed destructive cleanup.' }
}
Write-Output 'Verified cross-account Native cleanup uses the recorded owner and refuses a foreign pairing.'
