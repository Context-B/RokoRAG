# Native service updates run only in the elevated broker. Each recovery copy
# includes the executable directory and the service account's durable state.
$nativeRecovery = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG\Native-Recovery'
$nativeData = Join-Path $env:ProgramData 'RokoRAG\WinAgent'

function Get-ManagedNative {
    $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
    if (!$service) { return }
    if ($service.PathName -ine ('"' + $native + '"') -or
        $service.Description -ne 'RokoRAG native storage and credential service') {
        throw 'The existing Native service is not a managed RokoRAG service.'
    }
    return $service
}

function Get-NativeTree([string]$Root) {
    $directory = Get-Item -LiteralPath $Root -Force
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Native recovery does not support linked folders.' }
    foreach ($item in Get-ChildItem -LiteralPath $Root -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Native recovery does not support linked files.' }
        if ($item.PSIsContainer) { Get-NativeTree $item.FullName } else { $item }
    }
}

function Copy-NativeRecoveryTree([string]$From, [string]$To) {
    $files = @(Get-NativeTree $From)
    # Backup mode preserves the service account's ACLs and ownership without
    # supplying its logon password. Linked folders were rejected above.
    & (Join-Path $env:SystemRoot 'System32\robocopy.exe') $From $To /E /B /COPYALL /DCOPY:DAT /XJ /R:0 /W:0 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Could not copy Native recovery files (code $LASTEXITCODE)." }
    foreach ($file in $files) {
        $copied = Join-Path $To $file.FullName.Substring($From.Length + 1)
        if ((Get-FileHash -LiteralPath $file.FullName).Hash -ne (Get-FileHash -LiteralPath $copied).Hash) {
            throw 'A Native recovery file did not pass verification.'
        }
    }
}

function Assert-NativeUpdateReady($Service) {
    $manifest = Get-Content -LiteralPath (Join-Path $trusted 'release-manifest.json') -Raw | ConvertFrom-Json
    $target = Join-Path $trusted $manifest.native.executable
    if (!(Test-RuntimeNativeRelease $target $trusted) -or
        (Get-AuthenticodeSignature -LiteralPath $target).Status -ne 'Valid') {
        throw 'The bundled Native files did not pass signature and checksum checks.'
    }
    $sourceSignature = Get-AuthenticodeSignature -LiteralPath $native
    if ($sourceSignature.Status -ne 'Valid' -or $sourceSignature.SignerCertificate.Subject -ne
        (Get-AuthenticodeSignature -LiteralPath $target).SignerCertificate.Subject) {
        throw 'The installed Native executable does not have the expected publisher signature.'
    }
    $name = [string]$Service.StartName
    if ($name.StartsWith('.\')) { $name = $env:COMPUTERNAME + $name.Substring(1) }
    $sid = ([Security.Principal.NTAccount]$name).Translate([Security.Principal.SecurityIdentifier]).Value
    $identity = Join-Path $nativeData 'identity'
    if ((Get-Acl -LiteralPath $identity).GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid) {
        throw 'The service account does not own the saved Native identity.'
    }
    $bytes = (@(Get-NativeTree (Split-Path -Parent $native)) + @(Get-NativeTree $nativeData) | Measure-Object -Property Length -Sum).Sum
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($nativeRecovery))
    if ($drive.AvailableFreeSpace -lt ($bytes + 64MB)) { throw "Native recovery needs $bytes bytes for its snapshot and 64 MiB for service setup on $($drive.Name). Available: $($drive.AvailableFreeSpace) bytes." }
    return $sid
}

function Read-NativeTrust {
    $lines = & $native --trust-status
    if ($LASTEXITCODE -ne 0) { throw 'Native did not answer its local trust check.' }
    return ($lines -join "`n") | ConvertFrom-Json
}

function Get-ActiveController($Trust) {
    return (@($Trust.controllers | Where-Object { $_.active } | ForEach-Object { $_.id }) -join ',')
}

function Start-VerifiedNative {
    $service = Get-ManagedNative
    if ($service.State -ne 'Running') {
        Start-Service $service.Name
        (Get-Service $service.Name).WaitForStatus('Running', [TimeSpan]::FromSeconds(60))
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        try { return Read-NativeTrust }
        catch { if ([DateTime]::UtcNow -ge $deadline) { throw }; Start-Sleep -Seconds 1 }
    } while ($true)
}

function Stop-ManagedNative {
    $service = Get-ManagedNative
    if ($service.State -ne 'Stopped') {
        Stop-Service -Name $service.Name
        (Get-Service $service.Name).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(60))
    }
}

function Get-RecoveryPath($Id) {
    $idText = ([guid]$Id).ToString('N')
    if ($idText -eq '00000000000000000000000000000000') { throw 'A recovery transaction ID is required.' }
    foreach ($path in ($nativeRecovery, (Join-Path $nativeRecovery $idText))) {
        if ((Test-Path -LiteralPath $path) -and ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Native recovery folders must be local directories.'
        }
    }
    return Join-Path $nativeRecovery $idText
}

function Restore-NativeUpgrade($Id) {
    $backup = Get-RecoveryPath $Id
    if (Test-Path -LiteralPath (Join-Path $backup 'saved')) {
        Stop-ManagedNative
        $entries = @(@{Path=(Split-Path -Parent $native); Name='program'}, @{Path=$nativeData; Name='data'})
        # Older checkpoints have only the saved marker, written after verification.
        $inventory = Join-Path $backup 'inventory.json'
        if ([IO.File]::ReadAllText((Join-Path $backup 'saved')) -eq 'inventory') {
            $expected = [IO.File]::ReadAllText($inventory) | ConvertFrom-Json
            $count = 0
            foreach ($entry in $entries) {
                $source = Join-Path $backup $entry.Name
                foreach ($file in Get-NativeTree $source) {
                    $key = $entry.Name + '/' + $file.FullName.Substring($source.Length + 1)
                    if ($expected.$key -ne (Get-FileHash -LiteralPath $file.FullName).Hash) {
                        throw "Native rollback snapshot verification failed for $key."
                    }
                    $count++
                }
            }
            if ($count -ne @($expected.PSObject.Properties).Count) { throw 'The Native rollback snapshot is incomplete.' }
        }
        foreach ($entry in $entries) {
            $source = Join-Path $backup $entry.Name
            $null = @(Get-NativeTree $source)
            if (Test-Path -LiteralPath $entry.Path) {
                # These fixed service directories are selected by the broker.
                # Reject links before removing any failed candidate contents.
                $null = @(Get-NativeTree $entry.Path)
                Get-ChildItem -LiteralPath $entry.Path -Force | Remove-Item -Force -Recurse
            }
            Copy-NativeRecoveryTree $source $entry.Path
        }
    }
    $trust = Start-VerifiedNative
    $controller = Join-Path $backup 'controller'
    if ((Test-Path -LiteralPath $controller) -and [IO.File]::ReadAllText($controller) -ne (Get-ActiveController $trust)) {
        throw 'Native recovery could not verify the previous pairing.'
    }
    if (Test-Path -LiteralPath (Join-Path $backup 'saved')) { Save-NativeReleaseReceipt }
    return $trust
}

function Invoke-NativeUpgrade($Id) {
    $service = Get-ManagedNative
    if (!$service) { throw 'The Native service to update was not found.' }
    $sid = Assert-NativeUpdateReady $service
    $backup = Get-RecoveryPath $Id
    if (Test-Path -LiteralPath $backup) { throw 'A Native recovery copy already exists for this update. Recover it before retrying.' }
    New-Item -ItemType Directory -Path $backup -Force | Out-Null
    $trust = Start-VerifiedNative
    $controller = Get-ActiveController $trust
    [IO.File]::WriteAllText((Join-Path $backup 'controller'), $controller)
    Stop-ManagedNative
    Copy-NativeRecoveryTree (Split-Path -Parent $native) (Join-Path $backup 'program')
    Copy-NativeRecoveryTree $nativeData (Join-Path $backup 'data')
    $inventory = @{}
    foreach ($tree in 'program','data') {
        $source = Join-Path $backup $tree
        foreach ($file in Get-NativeTree $source) {
            $inventory[$tree + '/' + $file.FullName.Substring($source.Length + 1)] = (Get-FileHash -LiteralPath $file.FullName).Hash
        }
    }
    [IO.File]::WriteAllText((Join-Path $backup 'inventory.json'), ($inventory | ConvertTo-Json -Compress))
    # No live binaries or data have changed before this marker.
    [IO.File]::WriteAllText((Join-Path $backup 'saved'), 'inventory')
    Install-NativePayload $trusted (Split-Path -Parent $native)
    Set-RuntimeDirectoryAccess (Split-Path -Parent $native) $sid
    if (!(Test-RuntimeNativeRelease $native $trusted)) { throw 'The updated Native files failed verification.' }
    $after = Start-VerifiedNative
    if ((Get-ActiveController $after) -ne $controller) { throw 'The updated Native service did not preserve its pairing.' }
    Save-NativeReleaseReceipt
    return $after
}
