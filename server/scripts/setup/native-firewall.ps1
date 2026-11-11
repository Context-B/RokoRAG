#requires -Version 5.1
[CmdletBinding()]
param([ValidateSet('Functions','Watch')][string]$FirewallMode = 'Functions', [string]$WatchExecutable)
# Imported by elevated setup; Watch runs independently as SYSTEM.
$script:NativeFirewallGroup = 'RokoRAG installer - Native'
$script:NativeFirewallTask = 'RokoRAG Native WSL Firewall'
$script:LastNativeFirewallScope = $null

function Get-NativeWslNetwork {
    $networks = @(Get-HnsNetwork -ErrorAction Stop | Where-Object { $_.Name -in @('WSL','WSL (Hyper-V firewall)') -and $_.Type -eq 'ICS' })
    if ($networks.Count -ne 1) { throw 'A unique WSL NAT network was not found. No LAN-wide firewall exception will be created.' }
    $subnets = @($networks[0].Subnets)
    if ($subnets.Count -ne 1) { throw 'WSL NAT subnet is ambiguous.' }
    $subnet = [string]$subnets[0].AddressPrefix
    $gateway = [string]$subnets[0].GatewayAddress
    if ($subnet -notmatch '^\d{1,3}(\.\d{1,3}){3}/(\d{1,2})$' -or
        [int]$Matches[2] -lt 8 -or [int]$Matches[2] -gt 30) { throw 'Invalid WSL IPv4 subnet.' }
    $prefixLength = [int]($subnet.Split('/')[1])
    $networkAddress = [Net.IPAddress]::Parse($subnet.Split('/')[0])
    $address = [Net.IPAddress]::Parse($gateway)
    if ($address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) { throw 'Expected a WSL IPv4 gateway.' }
    $interfaces = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
        Where-Object { $_.IPAddress -eq $gateway })
    if ($interfaces.Count -ne 1) { throw 'Cannot identify the Windows WSL NAT interface.' }
    if ($interfaces[0].PrefixLength -ne $prefixLength) { throw 'WSL subnet differs from the Windows interface prefix.' }
    $bytes = $address.GetAddressBytes()
    for ($i=0; $i -lt 4; $i++) {
        $bits = [Math]::Min(8,[Math]::Max(0,$prefixLength - 8*$i))
        $bytes[$i] = $bytes[$i] -band (256 - [Math]::Pow(2,8-$bits))
    }
    if (([Net.IPAddress]::new($bytes)).ToString() -ne $networkAddress.ToString()) {
        throw 'WSL gateway is not in the advertised NAT subnet.'
    }
    $adapters = @(Get-NetAdapter -IncludeHidden -ErrorAction Stop | Where-Object { $_.InterfaceIndex -eq $interfaces[0].InterfaceIndex })
    if ($adapters.Count -ne 1 -or -not $adapters[0].Virtual -or $adapters[0].Name -notmatch '^vEthernet \(WSL(?: \(Hyper-V firewall\))?\)$') {
        throw 'The WSL gateway is not on the expected virtual interface.'
    }
    return @{ Subnet=$subnet; Gateway=$gateway; Interface=$adapters[0].Name }
}

function Get-OwnedNativeFirewallRule([string]$Name) {
    $rule = Get-NetFirewallRule -Name $Name -PolicyStore PersistentStore -ErrorAction SilentlyContinue
    if ($rule -and $rule.Group -ne $script:NativeFirewallGroup) { throw "Firewall rule $Name is owned by another administrator or application." }
    return $rule
}

function Disable-NativeWslRules {
    foreach ($port in @(7444,7446)) {
        $rule = Get-OwnedNativeFirewallRule "RokoRAG-Native-$port"
        if ($rule -and $rule.Description -eq 'RokoRAG installer: WSL NAT only' -and [string]$rule.Enabled -eq 'True') {
            Disable-NetFirewallRule -Name $rule.Name -PolicyStore PersistentStore -ErrorAction Stop | Out-Null
        }
    }
}

function Set-NativeFirewallRules([string]$Executable, $Network, [string[]]$Profiles = @('Domain','Private')) {
    $Executable = [IO.Path]::GetFullPath($Executable)
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { throw 'The Native executable for the firewall rule is missing.' }
    # Validate ownership for both before changing either rule.
    foreach ($port in @(7444,7446)) { $null = Get-OwnedNativeFirewallRule "RokoRAG-Native-$port" }
    foreach ($port in @(7444,7446)) {
        $parameters = @{
            Name="RokoRAG-Native-$port"; PolicyStore='PersistentStore'
            Description='RokoRAG installer: remote Docker'; Direction='Inbound'; Action='Allow'
            Enabled='True'; Program=$Executable; Protocol='TCP'; LocalPort=$port
            RemotePort='Any'; LocalAddress='Any'; RemoteAddress='Any'; InterfaceAlias='Any'
            Profile=$Profiles; EdgeTraversalPolicy='Block'
        }
        if ($Network) {
            $parameters.Description='RokoRAG installer: WSL NAT only'
            $parameters.RemoteAddress=$Network.Subnet
            $parameters.InterfaceAlias=$Network.Interface
            # WSL's virtual interface may have a Public profile. Interface and
            # exact subnet restrictions still exclude physical LAN interfaces.
            $parameters.Profile=@('Any')
        }
        if (Get-OwnedNativeFirewallRule $parameters.Name) {
            Set-NetFirewallRule @parameters -ErrorAction Stop | Out-Null
        } else {
            New-NetFirewallRule @parameters -DisplayName "RokoRAG Native TCP $port" -Group $script:NativeFirewallGroup -ErrorAction Stop | Out-Null
        }
    }
}

function Update-NativeWslFirewall([string]$Executable, [switch]$OnlyWhenChanged) {
    try {
        $network = Get-NativeWslNetwork
        $scope = "$Executable|$($network.Subnet)|$($network.Interface)"
        if (-not $OnlyWhenChanged -or $script:LastNativeFirewallScope -ne $scope) {
            Set-NativeFirewallRules $Executable $network
            $script:LastNativeFirewallScope = $scope
        }
        return $network
    } catch {
        # Never keep a stale subnet exception after network disappearance/change.
        Disable-NativeWslRules
        $script:LastNativeFirewallScope = $null
        throw
    }
}

function Stop-NativeFirewallTask {
    $task = Get-ScheduledTask -TaskName $script:NativeFirewallTask -ErrorAction SilentlyContinue
    if ($task) {
        if ($task.Description -ne 'RokoRAG installer: refresh WSL-only Native firewall rules') { throw 'The Native firewall task name is already in use.' }
        Stop-ScheduledTask -TaskName $script:NativeFirewallTask -ErrorAction Stop
        $deadline = [DateTime]::UtcNow.AddSeconds(20)
        while ((Get-ScheduledTask -TaskName $script:NativeFirewallTask -ErrorAction Stop).State -eq 'Running') {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'Previous firewall monitor did not stop. Firewall policy was not switched.' }
            Start-Sleep -Milliseconds 250
        }
        Unregister-ScheduledTask -TaskName $script:NativeFirewallTask -Confirm:$false -ErrorAction Stop
    }
}

function Initialize-NativeFirewall([string]$Executable, [string]$Layout, [string]$BundleRoot, [string]$Distribution) {
    if ($Layout -eq 'one-machine') {
        Stop-NativeFirewallTask
        try {
            $network = Get-NativeWslNetwork
            $routes = @(Invoke-RuntimeWsl @('-d',$Distribution,'--exec','ip','-j','-4','route','show','default') 15000 | ConvertFrom-Json)
            if ($routes.Count -ne 1 -or $routes[0].gateway -ne $network.Gateway) {
                throw 'The selected distribution does not use the detected WSL NAT gateway. No broader firewall scope will be substituted.'
            }
            Set-NativeFirewallRules $Executable $network
        } catch { Disable-NativeWslRules; throw }
        Write-Host "Native firewall: TCP 7444/7446 from WSL subnet $($network.Subnet) on $($network.Interface)."
        $helper = Join-Path $BundleRoot 'scripts\setup\native-firewall.ps1'
        $action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
            -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -File "' + $helper + '" -FirewallMode Watch -WatchExecutable "' + $Executable + '"')
        $trigger = New-ScheduledTaskTrigger -AtStartup
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -StartWhenAvailable `
            -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $script:NativeFirewallTask -Action $action -Trigger $trigger -Principal $principal `
            -Settings $settings -Description 'RokoRAG installer: refresh WSL-only Native firewall rules' -ErrorAction Stop | Out-Null
        Start-ScheduledTask -TaskName $script:NativeFirewallTask -ErrorAction Stop
        return $network
    }
    if (-not (Get-Command Get-NetFirewallProfile -ErrorAction SilentlyContinue)) {
        Write-Host 'Windows Firewall management is unavailable. Arrange inbound TCP 7444/7446 access to Native with your firewall administrator.'
        return
    }
    try { $profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore -ErrorAction Stop) }
    catch { throw 'Could not inspect Windows Firewall. Check firewall management permissions and rerun setup.' }
    Write-Host 'Windows Firewall detected. The Linux application needs to connect to Native on this Windows machine.'
    if (-not @($profiles | Where-Object { [string]$_.Enabled -eq 'True' }).Count) {
        Write-Host 'Windows Firewall is currently disabled. Setup can prepare the rules without enabling the firewall.'
    }
    Write-Host 'Setup can allow inbound TCP 7444 and 7446 for the installed Native executable.'
    Write-Host '1. Configure Windows Firewall for RokoRAG (recommended)'
    Write-Host '2. I will manage firewall access myself'
    do { $choice = Read-Host 'Choose 1 or 2 [1]' } until ($choice -in @('','1','2'))
    if ($choice -eq '2') {
        Write-Host 'Firewall settings were not changed. Allow the Linux Docker host to reach this executable on TCP 7444 and 7446:'
        Write-Host $Executable
        Write-Host 'Linux setup will verify connectivity when pairing.'
        return
    }
    Stop-NativeFirewallTask
    try {
        # Native is a network service. Network classification must not silently
        # disable it; restrict the exception to its executable and required ports.
        Set-NativeFirewallRules $Executable $null @('Any')
    } catch {
        throw "Could not configure Windows Firewall for Native. Run setup as Administrator. If firewall policy is centrally managed, ask your administrator to allow inbound TCP 7444 and 7446 for '$Executable'. Details: $($_.Exception.Message)"
    }
    Write-Host 'Windows Firewall configured for Native connections on TCP 7444 and 7446.'
    Write-Host 'Rules apply on all network profiles and only to the installed Native executable. Native still requires pairing and authentication.'
}

function Test-NativeFromWslDocker([string]$Distribution, [string]$Gateway) {
    $null = [Net.IPAddress]::Parse($Gateway)
    $name = 'rokorag-native-connectivity-' + [guid]::NewGuid().ToString('N')
    $docker = @('-d',$Distribution,'--exec','docker','--host','unix:///var/run/docker.sock')
    Write-Host 'Checking Docker-to-Native TCP access on 7444 and 7446 (the probe may download Ubuntu)...'
    try {
        $probe = 'for port in 7444 7446; do timeout 5 bash -c "echo > /dev/tcp/$1/$port" || exit 1; done'
        $null = Invoke-RuntimeWsl ($docker + @('run','--rm','--name',$name,'ubuntu:24.04','bash','-c',$probe,'probe',$Gateway)) 180000
    } catch {
        throw 'Docker cannot reach Native TCP 7444/7446 through the WSL gateway. Check Native listeners and effective Windows/organizational firewall policy. Pairing has not started.'
    } finally {
        try { $null = Invoke-RuntimeWsl ($docker + @('rm','-f',$name)) 15000 } catch { Write-Host "Could not confirm cleanup of probe $name." }
    }
    Write-Host 'Docker-to-Native TCP access verified. Deployment will separately authenticate the paired endpoints.'
}

if ($FirewallMode -eq 'Watch') {
    $ErrorActionPreference = 'Stop'
    $script:LastNativeFirewallScope = $null
    while ($true) {
        try { $null = Update-NativeWslFirewall $WatchExecutable -OnlyWhenChanged }
        catch { Write-Warning $_.Exception.Message }
        Start-Sleep -Seconds 30
    }
}
