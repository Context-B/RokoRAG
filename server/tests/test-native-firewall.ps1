# Exercise firewall and monitoring setup with mocked Windows commands to verify
# rules, task registration, and operator choices.
# Mocked Windows operations: does not change firewall rules, tasks or containers.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../scripts/setup/native-firewall.ps1')
function Assert($Condition,$Message) { if (-not $Condition) { throw $Message } }
$script:subnet='172.29.64.0/20'; $script:gateway='172.29.64.1'
$script:physical=$false; $script:missing=$false
function Get-HnsNetwork {
    if ($script:missing) { return @() }
    return @{Name='WSL';Type='ICS';Subnets=@(@{AddressPrefix=$script:subnet;GatewayAddress=$script:gateway})}
}
function Get-NetIPAddress { return @{IPAddress=$script:gateway;InterfaceIndex=55;PrefixLength=20} }
function Get-NetAdapter { return @{Name='vEthernet (WSL)';InterfaceIndex=55;Virtual=(-not $script:physical)} }
$network=Get-NativeWslNetwork
Assert ($network.Subnet -eq '172.29.64.0/20') 'WSL subnet must come from HNS'
$script:physical=$true
$rejected=$false
try { Get-NativeWslNetwork } catch { $rejected=$true }
Assert $rejected 'Physical adapters must not be accepted as WSL'
$script:physical=$false

$script:rules=@{}
$script:updates=0
function Test-Path { return $true }
function Get-NetFirewallRule { param($Name,$PolicyStore) return $script:rules[$Name] }
function New-NetFirewallRule {
    param($Name,$PolicyStore,$DisplayName,$Group,$Description,$Direction,$Action,$Enabled,$Program,$Protocol,
          $LocalPort,$RemotePort,$LocalAddress,$RemoteAddress,$InterfaceAlias,$Profile,$EdgeTraversalPolicy)
    $script:rules[$Name]=@{}+$PSBoundParameters
}
function Set-NetFirewallRule {
    param($Name,$PolicyStore,$Description,$Direction,$Action,$Enabled,$Program,$Protocol,
          $LocalPort,$RemotePort,$LocalAddress,$RemoteAddress,$InterfaceAlias,$Profile,$EdgeTraversalPolicy)
    foreach ($key in $PSBoundParameters.Keys) { $script:rules[$Name][$key]=$PSBoundParameters[$key] }
    $script:updates++
}
function Disable-NetFirewallRule { param($Name,$PolicyStore) $script:rules[$Name].Enabled='False' }
$exe='C:\Program Files\RokoRAG\releases\test\native\win-x64\RokoRAG.Agent.Host.exe'
$null=Update-NativeWslFirewall $exe
Assert ($script:rules.Count -eq 2) 'Exactly two TCP rules expected'
foreach ($rule in $script:rules.Values) {
    Assert ($rule.Protocol -eq 'TCP' -and $rule.LocalPort -in @(7444,7446)) 'Unexpected exposed endpoint'
    Assert ($rule.RemoteAddress -eq $script:subnet -and $rule.InterfaceAlias -eq 'vEthernet (WSL)') 'Rule must restrict both subnet and interface'
    Assert ($rule.Program -eq $exe) 'Rule must restrict executable'
}
$script:subnet='172.30.0.0/20'; $script:gateway='172.30.0.1'
$null=Update-NativeWslFirewall $exe
Assert ($script:rules.Count -eq 2 -and $script:updates -eq 2) 'Subnet change must update stable rules'
Assert ($script:rules['RokoRAG-Native-7446'].RemoteAddress -eq $script:subnet) 'Stale subnet retained'
$null=Update-NativeWslFirewall $exe -OnlyWhenChanged
Assert ($script:updates -eq 2) 'Unchanged monitor scope must not continuously rewrite rules'
$script:missing=$true
try { Update-NativeWslFirewall $exe } catch { }
Assert ($script:rules['RokoRAG-Native-7446'].Enabled -eq 'False') 'Network loss must disable stale WSL rule'
$script:missing=$false
Set-NativeFirewallRules $exe $null @('Domain','Private')
Assert ($script:rules['RokoRAG-Native-7446'].RemoteAddress -eq 'Any') 'Remote deployment should not require a fixed peer IP'
Assert (($script:rules['RokoRAG-Native-7446'].Profile -join ',') -eq 'Domain,Private') 'Remote profile scope is incorrect'
$script:rules['RokoRAG-Native-7446'].Group='Another administrator'
$previous=$script:updates
$rejected=$false
try { Set-NativeFirewallRules $exe $network } catch { $rejected=$true }
Assert ($rejected -and $script:updates -eq $previous) 'Foreign rule collision must not mutate either rule'

$script:commands=[Collections.Generic.List[object]]::new()
$script:probeFails=$false
function Invoke-RuntimeWsl {
    param($Arguments,$Timeout)
    $script:commands.Add($Arguments)
    if ('ip' -in $Arguments) { return ('[{"gateway":"' + $script:gateway + '"}]') }
    if ($script:probeFails -and 'run' -in $Arguments) { throw 'TCP timeout' }
}
Test-NativeFromWslDocker 'Ubuntu' '172.29.64.1'
Assert ($script:commands.Count -eq 2 -and 'rm' -in $script:commands[1]) 'Probe must clean up only its named container'
$script:probeFails=$true
$failed=$false
try { Test-NativeFromWslDocker 'Ubuntu' '172.29.64.1' } catch { $failed=$_.Exception.Message.Contains('Pairing has not started') }
Assert ($failed -and $script:commands.Count -eq 4) 'Connection failure must stop setup and still clean up the probe'

# Registration uses SYSTEM (no runtime-account password) and a hidden boot task.
$script:rules['RokoRAG-Native-7446'].Group=$script:NativeFirewallGroup
function Get-ScheduledTask { return $null }
function New-ScheduledTaskAction {
    param($Execute,$Argument)
    Assert ($Argument.Contains('-WindowStyle Hidden') -and $Argument.Contains('-FirewallMode Watch')) 'Monitor must start hidden in watch mode'
    return @{Execute=$Execute;Arguments=$Argument}
}
function New-ScheduledTaskTrigger { param([switch]$AtStartup) Assert $AtStartup 'Monitor requires boot trigger'; return @{} }
function New-ScheduledTaskPrincipal {
    param($UserId,$LogonType,$RunLevel)
    Assert ($UserId -eq 'SYSTEM' -and $LogonType -eq 'ServiceAccount') 'Firewall privileges must not be granted to runtime account'
    return @{}
}
function New-ScheduledTaskSettingsSet {
    param($ExecutionTimeLimit,$RestartCount,$RestartInterval,$MultipleInstances,[switch]$StartWhenAvailable,
          [switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries)
    Assert ($ExecutionTimeLimit -eq [TimeSpan]::Zero) 'Monitor must not expire'
    return @{}
}
$script:registered=$false; $script:taskStarted=$false
function Register-ScheduledTask { param($TaskName,$Action,$Trigger,$Principal,$Settings,$Description) $script:registered=$true }
function Start-ScheduledTask { param($TaskName) $script:taskStarted=$true }
$null=Initialize-NativeFirewall $exe 'one-machine' 'C:\Program Files\RokoRAG\releases\test' 'Ubuntu'
Assert ($script:registered -and $script:taskStarted) 'Monitor must be registered and started'
function Get-NetFirewallProfile { return @{Enabled='True'} }
function Read-Host { return '1' }
$null=Initialize-NativeFirewall $exe 'two-machine' 'C:\Program Files\RokoRAG' ''
foreach ($rule in $script:rules.Values) {
    Assert (($rule.Profile -join ',') -eq 'Any') 'Network classification must not block Native'
    Assert ($rule.Program -eq $exe -and $rule.Protocol -eq 'TCP' -and $rule.LocalPort -in @(7444,7446)) 'Automatic rules must remain program/port restricted'
}
Assert ($script:rules.Count -eq 2) 'Setup must reuse its existing rules'
$previous=$script:updates
function Read-Host { return '2' }
$null=Initialize-NativeFirewall $exe 'two-machine' 'C:\Program Files\RokoRAG' ''
Assert ($script:updates -eq $previous) 'Administrator-managed firewall choice must not change rules'
Write-Host 'Native firewall tests passed; no Windows configuration changed.'
