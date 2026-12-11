# Embedded in the bootstrapper so a newer bundle can recover an orphan left by
# an earlier MSI. Inspect all consumers under elevation before removing anything.
function Get-NativeConsumerDisposition($Installer, [string]$DepartingSid, [guid]$Controller, [string]$ProgramRoot) {
    # Application.msi is per-user. ProductName is also readable for advertised
    # packages, which Windows returns alongside installed products.
    foreach ($product in $Installer.ProductsEx('', 'S-1-1-0', 3)) {
        if ($product.InstallProperty('ProductName') -eq 'RokoRAG Windows application') { return 20 }
    }
    foreach ($profile in Get-CimInstance Win32_UserProfile) {
        if ($profile.Special -or $profile.SID -eq $DepartingSid) { continue }
        $vendor = Join-Path $profile.LocalPath 'AppData\Local\RokoRAG'
        if ((Test-Path -LiteralPath (Join-Path $vendor 'setup\deployment.json')) -or
            (Test-Path -LiteralPath (Join-Path $vendor 'Programs\RokoRAG.Setup.exe'))) { return 34 }
    }
    $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
    $agent = Join-Path $ProgramRoot 'Native\RokoRAG.Agent.Host.exe'
    if (!$service) {
        # A remaining setup MSI does not establish ownership of an arbitrary
        # Native directory. On retry, recognize a leftover packaged executable.
        if (!(Test-Path -LiteralPath (Split-Path -Parent $agent))) { return 0 }
        $client = Find-PackagedNativeClient $ProgramRoot
        if (!(Test-NativeRemovalReceipt $agent $Controller) -and
            (!(Test-Path -LiteralPath $agent -PathType Leaf) -or
            !$client -or (Get-FileHash -LiteralPath $agent).Hash -ne (Get-FileHash -LiteralPath $client).Hash)) {
            $script:cleanupError = "No matching removal record or packaged executable for $agent."
            return 22
        }
        return 0
    }
    if ($service.Description -ne 'RokoRAG native storage and credential service' -or
        $service.PathName -ine ('"' + $agent + '"')) {
        $script:cleanupError = "Unexpected service registration for $agent. Registered path: $($service.PathName)."
        return 22
    }
    if ($service.State -in 'Stopped','Stop Pending' -and (Test-NativeRemovalReceipt $agent $Controller)) { return 0 }
    $startedForInspection = $false
    if ($service.State -eq 'Stopped' -and (Test-Path -LiteralPath $agent -PathType Leaf)) {
        $registration = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent'
        if ($registration.RokoRAGProvisioner -eq 'WSLC' -and (Test-NativeCleanupRelease (Find-PackagedNativeClient $ProgramRoot) $agent)) {
            Start-Service -Name RokoRAGNativeAgent -ErrorAction Stop
            $startedForInspection = $true
        }
    }
    $approved = $false
    try {
        if ($startedForInspection) { $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'" }
        if ($service.State -ne 'Running') {
            $script:cleanupError = "Cannot check the consumers of $agent while its service is $($service.State)."
            return 22
        }
        # Historical release markers and firewall rules survive older uninstalls.
        # Establish the binary identity and check the running service's consumers.
        $client = Find-PackagedNativeClient $ProgramRoot
        if (!(Test-NativeCleanupRelease $client $agent)) {
            $script:cleanupError = "No matching package, installation checksum, or verified WSLC publisher for $agent."
            return 22
        }
        try { $trust = Read-PackagedNativeTrust $service $agent }
        catch { $script:cleanupError = "Could not read pairings from $agent. $($_.Exception.Message)"; return 23 }
        if ($null -eq $trust -or $trust.controllers -isnot [array]) { return 23 }
        $paired = $false
        foreach ($item in $trust.controllers) {
            if ($item.active -isnot [bool]) { return 23 }
            if ($item.active) {
                if ($Controller -eq [guid]::Empty) { return 24 }
                if ([guid]$item.id -ne $Controller) { return 25 }
                $paired = $true
            }
        }
        if (!$paired) {
            $serviceKey = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent'
            if ($serviceKey.RokoRAGProvisioner -ne 'WSLC') { return 24 }
        }
        $approved = $true
        return 0
    } finally {
        if ($startedForInspection -and !$approved) { Stop-Service -Name RokoRAGNativeAgent -ErrorAction Stop }
    }
}

function Find-PackagedNativeClient([string]$ProgramRoot) {
    # Use the MSI-installed executable as package or publisher evidence.
    $setup = Join-Path $ProgramRoot 'Setup'
    if (![IO.Directory]::Exists($setup)) { return }
    Get-ChildItem -LiteralPath $setup -Directory |
        Where-Object { $_.Name -match '^\d+\.\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName 'native-release\native\win-x64\RokoRAG.Agent.Host.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}

function Test-NativeRemovalReceipt([string]$Agent, [guid]$Controller) {
    $receipt = Get-ItemProperty 'HKLM:\SOFTWARE\Context B\RokoRAG\NativeOwnership' -ErrorAction SilentlyContinue
    # A retry may follow successful credential cleanup and partial file removal.
    return ($receipt.RemovalInstance -and $receipt.RemovalHash -and $receipt.RemovalController -eq $Controller.ToString('D') -and
        (!(Test-Path -LiteralPath $Agent) -or $receipt.RemovalHash -eq (Get-FileHash -LiteralPath $Agent).Hash))
}

function Test-NativeCleanupRelease([string]$Client, [string]$Agent) {
    for ($path = $Agent; $path; $path = [IO.Path]::GetDirectoryName($path)) {
        if ((Get-Item -LiteralPath $path -Force -ErrorAction Stop).Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    }
    $hash = (Get-FileHash -LiteralPath $Agent).Hash
    if ($Client -and $hash -eq (Get-FileHash -LiteralPath $Client).Hash) { return $true }
    $key = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent'
    if ($key.RokoRAGProvisioner -ne 'WSLC') { return $false }
    if ($key.RokoRAGReleaseSha256) { return $key.RokoRAGReleaseSha256 -eq $hash }
    if (!$Client) { return $false }
    # Older installs lack a checksum receipt. Use the same publisher check as
    # Native upgrade and communicate only with the service through its pipe.
    $packaged = Get-AuthenticodeSignature -LiteralPath $Client
    $installed = Get-AuthenticodeSignature -LiteralPath $Agent
    return ($installed.Status -eq 'Valid' -and $packaged.Status -eq 'Valid' -and
        $installed.SignerCertificate.Subject -eq $packaged.SignerCertificate.Subject)
}

function Read-PackagedNativeTrust($Service, [string]$Agent, [string]$Operation = 'status') {
    $reply = [RokoRuntimeSecurity]::NativeCleanupRequest($Service.ProcessId, $Agent, $Operation) | ConvertFrom-Json
    if ($reply.ok -ne $true) { throw "Native at $Agent rejected $Operation ($($reply.error))." }
    return $reply.result
}

function Remove-LastNative([string]$DepartingSid, [guid]$Controller, [switch]$Purge) {
    $ErrorActionPreference = 'Stop'
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG'
    $deployment = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Context B\RokoRAG\DeploymentRemoval' -ErrorAction SilentlyContinue
    if ($deployment) {
        if (!$Purge -or $deployment.Cleaned -ne 1) { return 20 }
        $DepartingSid = $deployment.AccountSid
        $Controller = if ($deployment.Controller) { [guid]$deployment.Controller } else { [guid]::Empty }
        # An explicit machine uninstall still has to prove Native belongs to
        # the departing deployment before removing credentials or its service.
        $reason = Get-NativeConsumerDisposition $installer $DepartingSid $Controller $root
        if ($reason -eq 25) { return 24 }
        if ($reason) { return $reason }
    }
    if ($Purge) {
        $agent = Join-Path $root 'Native\RokoRAG.Agent.Host.exe'
        $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
        if ($service -and $service.PathName -ine ('"' + $agent + '"')) { return 22 }
    } else {
        $reason = Get-NativeConsumerDisposition $installer $DepartingSid $Controller $root
        if ($reason) { return $reason }
    }
    # Enumerate by the stable MSI family, including the orphaned 0.2.50 product.
    # Keep the MSI permanent in Burn; its related-uninstall path runs on updates.
    $codes = @($installer.RelatedProducts('{705130C3-394C-4F44-A3E3-027B6A4A322B}'))
    foreach ($code in $codes) {
        if (@($installer.ProductsEx($code, '', 4)).Count -ne 1 -or
            $installer.ProductInfo($code,'InstalledProductName') -ne 'RokoRAG Native setup components') { return 26 }
    }
    $credentialError = $null
    try { Start-NativeDataRemoval $root $Controller -Purge:($Purge -and !$deployment) }
    catch {
        if (!$Purge -or $deployment) { $script:cleanupError = $_.Exception.Message; return 35 }
        # Earlier agents lacked the secret-removal RPC. Retire their files,
        # machine keys and installer-created runtime account directly below.
        $credentialError = "Could not verify Credential Manager cleanup for '$($service.StartName)': $($_.Exception.Message)"
    }
    try { Uninstall-NativeApplication -ProgramRoot $root -Confirmed -StopUnresponsiveService | Out-Null }
    catch { $script:cleanupError = $_.Exception.Message; return 27 }
    # Verify runtime removal before retiring the MSI that supplies the recovery client.
    if (Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'") { return 30 }
    if (Test-Path -LiteralPath (Join-Path $root 'Native')) { return 31 }
    if (Get-NetFirewallRule -PolicyStore PersistentStore | Where-Object Group -eq 'RokoRAG installer - Native') { return 32 }
    if (Get-ScheduledTask | Where-Object TaskName -eq 'RokoRAG Native WSL Firewall') { return 33 }
    try { Complete-NativeDataRemoval $root $Controller -Purge:($Purge -and !$deployment) }
    catch { $script:cleanupError = $_.Exception.Message; return 36 }
    $result = 0
    foreach ($code in $codes) {
        $id = ([guid]$code).ToString('B')
        $process = Start-Process -FilePath (Join-Path ([Environment]::SystemDirectory) 'msiexec.exe') -ArgumentList "/x $id /qn /norestart" -Wait -PassThru -WindowStyle Hidden
        if ($process.ExitCode -eq 3010) { $result = 3010 }
        elseif ($process.ExitCode -notin 0,1605) { return 28 }
    }
    if ($result -eq 0 -and @($installer.RelatedProducts('{705130C3-394C-4F44-A3E3-027B6A4A322B}')).Count) { return 28 }
    if ($credentialError) { $script:cleanupError = $credentialError; return 37 }
    return $result
}

# Keep the verified instance in an administrator-owned record across service
# removal. A failed file deletion must not require recreating the old service.
function Start-NativeDataRemoval([string]$Root, [guid]$Controller, [switch]$Purge) {
    $record = 'SOFTWARE\Context B\RokoRAG\NativeOwnership'
    $key = [Microsoft.Win32.Registry]::LocalMachine.CreateSubKey($record)
    try {
        $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
        if (!$service) {
            if ($key.GetValue('RemovalInstance') -and $key.GetValue('RemovalController') -ne $Controller.ToString('D')) {
                throw 'Native removal belongs to another deployment.'
            }
            return
        }
        $agent = Join-Path $Root 'Native\RokoRAG.Agent.Host.exe'
        if ($service.State -in 'Stopped','Stop Pending' -and (Test-NativeRemovalReceipt $agent $Controller)) { return }
        $client = Find-PackagedNativeClient $Root
        if ($service.PathName -ine ('"' + $agent + '"') -or !(Test-NativeCleanupRelease $client $agent)) {
            throw "Native service ownership changed at $agent."
        }
        if ($Purge -and $service.State -eq 'Stopped') {
            Start-Service -Name RokoRAGNativeAgent -ErrorAction Stop
            $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
        }
        $trust = Read-PackagedNativeTrust $service $agent
        if (!$Purge -and ($trust.controllers -isnot [array] -or @($trust.controllers | Where-Object {
            $_.active -isnot [bool] -or ($_.active -and [guid]$_.id -ne $Controller)
        }).Count)) { throw "Native pairing changed at $agent." }
        $instance = [guid]$trust.instance_id
        if ($instance -eq [guid]::Empty) { throw 'Missing Native instance identifier.' }
        $reply = Read-PackagedNativeTrust $service $agent 'remove-installation-secrets'
        if ($reply.removed -ne $true) {
            throw 'The runtime account could not remove its installation secrets.'
        }
        $key.SetValue('RemovalController', $Controller.ToString('D'))
        $key.SetValue('RemovalHash', (Get-FileHash -LiteralPath $agent).Hash)
        $key.SetValue('RemovalInstance', $instance.ToString('D'))
    } finally { $key.Dispose() }
}

function Complete-NativeDataRemoval([string]$Root, [guid]$Controller, [switch]$Purge) {
    $record = 'SOFTWARE\Context B\RokoRAG\NativeOwnership'
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($record, $true)
    $data = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\WinAgent'
    $recovery = Join-Path $Root 'Native-Recovery'
    # Windows PowerShell can follow junctions during recursive deletion. Validate
    # the absolute root and every descendant before deleting any keys or files.
    function Check-Unlinked([string]$path) {
        for ($parent = [IO.Path]::GetFullPath($path); $parent; $parent = [IO.Path]::GetDirectoryName($parent)) {
            if ([IO.File]::GetAttributes($parent) -band [IO.FileAttributes]::ReparsePoint) { throw "Linked uninstall path: $parent" }
        }
    }
    function Visit-Tree([string]$path, [bool]$delete) {
        Check-Unlinked $path
        if ([IO.Directory]::Exists($path)) {
            foreach ($child in [IO.Directory]::GetFileSystemEntries($path)) { Visit-Tree $child $delete }
            if ($delete) { [IO.Directory]::Delete($path) }
        } elseif ($delete) { [IO.File]::Delete($path) }
    }
    try {
        $targets = @($data, $recovery | Where-Object { Test-Path -LiteralPath $_ })
        if (Test-Path -LiteralPath $Root) {
            $targets += @(Get-ChildItem -LiteralPath $Root -Directory -Filter 'Native-backup-*' | Where-Object {
                $_.Name -cmatch '^Native-backup-[0-9a-f]{32}$' -and [IO.File]::Exists((Join-Path $_.FullName 'RokoRAG.Agent.Host.exe'))
            } | Select-Object -ExpandProperty FullName)
        }
        if ($targets.Count) {
            if (!$Purge -and (!$key -or !$key.GetValue('RemovalInstance') -or $key.GetValue('RemovalController') -ne $Controller.ToString('D'))) {
                throw "Cannot verify Native data ownership at $data."
            }
            if (!$Purge) { $instance = [guid]$key.GetValue('RemovalInstance') }
            foreach ($path in $targets) { Visit-Tree $path $false }
            $ownedKeys = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
            foreach ($path in $targets) {
                foreach ($file in Get-ChildItem -LiteralPath $path -Recurse -File -Filter 'native-trust-v2.json') {
                    $trust = [IO.File]::ReadAllText($file.FullName) | ConvertFrom-Json
                    if ($Purge) { $instance = [guid]$trust.instance }
                    elseif ([guid]$trust.instance -ne $instance) { throw "Foreign Native identity at $($file.FullName)." }
                    $names = @($trust.root_key, $trust.serving_key) + @($trust.issuers | ForEach-Object key)
                    foreach ($name in $names) {
                        if (!$name -or !$name.StartsWith("RokoRAG.CA.$($instance.ToString('N')).", [StringComparison]::Ordinal)) {
                            throw "Invalid CNG ownership in $($file.FullName)."
                        }
                        [void]$ownedKeys.Add($name)
                    }
                }
            }
            # Complete the ownership check across all recovery copies before
            # deleting a key that could also be referenced by another copy.
            $provider = [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider
            $scope = [Security.Cryptography.CngKeyOpenOptions]::MachineKey
            foreach ($name in $ownedKeys) {
                if ([Security.Cryptography.CngKey]::Exists($name,$provider,$scope)) {
                    $cng = [Security.Cryptography.CngKey]::Open($name,$provider,$scope)
                    try { $cng.Delete() } finally { $cng.Dispose() }
                }
            }
            foreach ($path in $targets) { Visit-Tree $path $true }
        }
        if ($key) {
            foreach ($sidText in $key.GetSubKeyNames()) {
                $sid = [Security.Principal.SecurityIdentifier]$sidText
                $bytes = New-Object byte[] $sid.BinaryLength
                $sid.GetBinaryForm($bytes,0)
                $account = $key.OpenSubKey($sidText)
                try {
                    foreach ($right in 'SeServiceLogonRight','SeBatchLogonRight') {
                        if ($account.GetValue($right)) { [RokoRuntimeSecurity]::RemoveRight($bytes,$right) }
                    }
                    if ($account.GetValue('CreatedAccount') -and (Get-LocalUser | Where-Object SID -eq $sid)) {
                        Remove-LocalUser -SID $sid
                    }
                } finally { $account.Dispose() }
                $key.DeleteSubKey($sidText)
            }
        }
    } finally { if ($key) { $key.Dispose() } }
    [Microsoft.Win32.Registry]::LocalMachine.DeleteSubKey($record, $false)
}
