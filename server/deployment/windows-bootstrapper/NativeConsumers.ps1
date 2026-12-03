# Embedded in the bootstrapper so a newer bundle can recover an orphan left by
# an earlier MSI. Inspect all consumers under elevation before removing anything.
function Get-NativeConsumerDisposition($Installer, [string]$DepartingSid, [guid]$Controller, [string]$ProgramRoot) {
    if ((Test-Path -LiteralPath (Join-Path $ProgramRoot '.release-bundle')) -or
        (Test-Path -LiteralPath (Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\installations\rokorag\settings.json'))) { return 21 }
    foreach ($product in $Installer.ProductsEx('', 'S-1-1-0', 7)) {
        if ($product.InstallProperty('InstalledProductName') -eq 'RokoRAG Windows application') { return 20 }
    }
    foreach ($profile in Get-CimInstance Win32_UserProfile) {
        if ($profile.Special -or $profile.SID -eq $DepartingSid) { continue }
        $vendor = Join-Path $profile.LocalPath 'AppData\Local\RokoRAG'
        if ((Test-Path -LiteralPath (Join-Path $vendor 'setup\deployment.json')) -or
            (Test-Path -LiteralPath (Join-Path $vendor 'Programs\RokoRAG.Setup.exe'))) { return 20 }
    }
    # A checkout-based two-machine setup can have no installed release marker.
    # Its managed remote-Docker firewall configuration still identifies it.
    if (Get-NetFirewallRule -PolicyStore PersistentStore -ErrorAction Stop | Where-Object {
        $_.Group -eq 'RokoRAG installer - Native' -and $_.Description -eq 'RokoRAG installer: remote Docker'
    } | Select-Object -First 1) { return 21 }
    $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
    $agent = Join-Path $ProgramRoot 'Native\RokoRAG.Agent.Host.exe'
    if (!$service) {
        # A remaining setup MSI does not establish ownership of an arbitrary
        # Native directory. On retry, recognize a leftover packaged executable.
        if (!(Test-Path -LiteralPath (Split-Path -Parent $agent))) { return 0 }
        $client = Find-PackagedNativeClient $ProgramRoot
        if (!$client -or !(Test-Path -LiteralPath $agent -PathType Leaf) -or
            (Get-FileHash -LiteralPath $agent).Hash -ne (Get-FileHash -LiteralPath $client).Hash) { return 22 }
        return 0
    }
    if ($service.Description -ne 'RokoRAG native storage and credential service' -or
        $service.PathName -ine ('"' + $agent + '"') -or $service.State -ne 'Running') { return 22 }
    $trust = Read-PackagedNativeTrust $ProgramRoot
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
    return 0
}

function Find-PackagedNativeClient([string]$ProgramRoot) {
    # Query through the MSI-installed copy. The deployed service can run
    # under a different Windows identity and its binary is not our UAC helper.
    Get-ChildItem -LiteralPath (Join-Path $ProgramRoot 'Setup') -Directory |
        Where-Object { $_.Name -match '^\d+\.\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName 'native-release\native\win-x64\RokoRAG.Agent.Host.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}

function Read-PackagedNativeTrust([string]$ProgramRoot) {
    $client = Find-PackagedNativeClient $ProgramRoot
    if (!$client) { return }
    $lines = & $client --trust-status
    if ($LASTEXITCODE -eq 0) { return (($lines -join "`n") | ConvertFrom-Json) }
}

function Remove-LastNative([string]$DepartingSid, [guid]$Controller) {
    $ErrorActionPreference = 'Stop'
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $root = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG'
    $reason = Get-NativeConsumerDisposition $installer $DepartingSid $Controller $root
    if ($reason) { return $reason }
    # Enumerate by the stable MSI family, including the orphaned 0.2.50 product.
    # Keep the MSI permanent in Burn; its related-uninstall path runs on updates.
    $codes = @($installer.RelatedProducts('{705130C3-394C-4F44-A3E3-027B6A4A322B}'))
    foreach ($code in $codes) {
        if (@($installer.ProductsEx($code, '', 4)).Count -ne 1 -or
            $installer.ProductInfo($code,'InstalledProductName') -ne 'RokoRAG Native setup components') { return 26 }
    }
    try { Uninstall-NativeApplication -ProgramRoot $root -Confirmed | Out-Null }
    catch { return 27 }
    $result = 0
    foreach ($code in $codes) {
        $id = ([guid]$code).ToString('B')
        $process = Start-Process -FilePath (Join-Path ([Environment]::SystemDirectory) 'msiexec.exe') -ArgumentList "/x $id /qn /norestart" -Wait -PassThru -WindowStyle Hidden
        if ($process.ExitCode -eq 3010) { $result = 3010 }
        elseif ($process.ExitCode -notin 0,1605) { return 28 }
    }
    return $result
}
