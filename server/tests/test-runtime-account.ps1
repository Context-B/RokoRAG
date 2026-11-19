# Exercise runtime credential, service, and task setup against doubles for Windows
# account and service operations.
# No account, service, task, profile, or WSL mutations. Windows operations are mocked.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../scripts/setup/runtime-account.ps1')
Add-Type -Path (Join-Path $PSScriptRoot '../scripts/setup/runtime-security.cs')
Add-Type -Path (Join-Path $PSScriptRoot '../scripts/setup/runtime-pipe.cs')
function Assert($Condition,[string]$Message) { if (-not $Condition) { throw $Message } }
$script:answers = [Collections.Generic.Queue[string]]::new()
function Read-Host { param($Prompt) return $script:answers.Dequeue() }
foreach ($answer in @('rokorag', 'DOMAIN\managed$', ' .\rokorag ')) { $script:answers.Enqueue($answer) }
Assert ((Read-RuntimeAccountName '') -eq ($env:COMPUTERNAME + '\rokorag')) 'Invalid entries should reprompt before accepting the local account'
Assert ($script:answers.Count -eq 0) 'Prompt did not consume invalid entries'
$script:answers.Enqueue('')
Assert ((Read-RuntimeAccountName '') -eq [Security.Principal.WindowsIdentity]::GetCurrent().Name) 'Enter must select the account running setup'
$script:answers.Enqueue('   ')
Assert ((Read-RuntimeAccountName '') -eq [Security.Principal.WindowsIdentity]::GetCurrent().Name) 'Whitespace must accept the displayed default'
Assert ((Read-RuntimeAccountName ' DOMAIN\user ') -eq 'DOMAIN\user') 'Explicit account should be trimmed'
$script:answers.Enqueue('q')
$cancelled=$false
try { Read-RuntimeAccountName '' } catch { $cancelled = $_.Exception.Data['SetupInputError'] -eq $true }
Assert $cancelled 'Cancellation must produce an actionable input error'
$invalid=$false
try { Read-RuntimeAccountName 'unqualified' } catch { $invalid = $_.Exception.Data['SetupInputError'] -eq $true }
Assert $invalid 'Invalid explicit account must fail without prompting'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$script:serviceAccount = $account
$secret = ConvertTo-SecureString 'test-only-not-a-real-password' -AsPlainText -Force
$credential = [Management.Automation.PSCredential]::new($account,$secret)
$runtime = @{ Name=$account; Sid=$sid; Credential=$credential }
$script:started = $false
$script:created = $false
$script:existing = $false
$script:changed = $false
$native = 'C:\Program Files\RokoRAG\Native\RokoRAG.Agent.Host.exe'
function Test-Path { return $false }
function New-Item { }
function Set-RuntimeDirectoryAccess { }
function Install-NativePayload {
    Assert (-not $script:started) 'Stop Native before replacing binaries'
}
function Install-NativeAudit { return $true }
function Test-NativeAuditReady { return $true }
function Initialize-NativeFirewall {
    param($Executable)
    Assert ($Executable -eq $native) 'Firewall must target the stable executable'
}
function Grant-RuntimeLogon { param($Runtime,$Right) Assert ($Right -eq 'SeServiceLogonRight') 'Wrong service right' }
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_Service') {
        if ($script:existing -or $script:started) {
            return @{ Name='RokoRAGNativeAgent'; StartName=$script:serviceAccount; ProcessId=1234;
                State= $(if ($script:started) { 'Running' } else { 'Stopped' });
                Description='RokoRAG native storage and credential service'; PathName=('"'+$native+'"') }
        }
        return $null
    }
    if ($script:started) { return @{ ProcessId=1234; ExecutablePath=$native } }
    return $null
}
function Invoke-CimMethod {
    param($InputObject,$MethodName,$Arguments)
    if ($MethodName -eq 'Change') {
        Assert ($Arguments.StartName -eq $account) 'Wrong update account'
        Assert ($Arguments.StartPassword -eq 'test-only-not-a-real-password') 'Password did not reach Windows API'
        Assert ($Arguments.PathName -eq ('"'+$native+'"')) 'Unsafe service executable path'
        $script:changed = $true
        return @{ ReturnValue=0 }
    }
    return @{ ReturnValue=0; Sid=$sid }
}
function New-Service {
    param($Name,$BinaryPathName,$DisplayName,$Description,$StartupType,$Credential)
    Assert ($Credential -is [Management.Automation.PSCredential]) 'Service must receive credential object'
    Assert ($Credential.UserName -eq $account) 'Wrong service account'
    Assert ($BinaryPathName -eq ('"'+$native+'"')) 'Service path must be quoted'
    Assert (-not $BinaryPathName.Contains('test-only')) 'Password leaked into command line'
    $script:created = $true
}
function Start-Service { $script:started = $true }
function Get-Service {
    $mock = [pscustomobject]@{}
    $mock | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value { param($State,$Timeout) }
    return $mock
}
function Get-NetTCPConnection { return @{ OwningProcess=1234 } }
function Remove-LegacyRuntimeTask { }
function Initialize-RuntimeNativeIdentity($Runtime, $NativeApp, $DataDirectory) {
    Assert ($Runtime.Sid -eq $sid) 'Machine key access must be granted to the selected runtime account'
    Assert ($NativeApp -eq $native) 'Provisioning must use the installed executable'
    Assert (-not $script:started) 'Provision identity before starting the service'
}
Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG\releases\test'
Assert $script:created 'Service was not created'
$script:started=$false; $script:existing=$true
Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG\releases\test'
Assert $script:changed 'Existing service credentials were not updated'
$script:stoppedForUpgrade=$false
function Stop-Service { $script:started=$false; $script:stoppedForUpgrade=$true }
Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG\releases\test'
Assert ($script:stoppedForUpgrade -and $script:started) 'Upgrade must stop and restart the managed service'
if ($account.StartsWith($env:COMPUTERNAME + '\',[StringComparison]::OrdinalIgnoreCase)) {
    $script:serviceAccount = '.\' + $account.Split('\',2)[1]
    $script:changed=$false; $script:started=$false
    Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG\releases\test'
    Assert $script:changed 'SCM local-account shorthand must resolve to the same SID'
    $script:serviceAccount=$account
}
# Fail before touching a service if the existing key store belongs to another account.
$script:started=$false; $script:created=$false; $script:existing=$false
function Initialize-RuntimeNativeIdentity { return $false }
$ready = Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG\releases\test'
Assert ($script:created -and -not $script:started -and $ready -eq $false) 'Audit-blocked initialization must leave service installed without claiming startup succeeded'
function Test-Path { return $true }
function Get-Acl {
    $mock=[pscustomobject]@{}
    $mock | Add-Member ScriptMethod GetOwner { param($Type) return [Security.Principal.SecurityIdentifier]'S-1-5-18' }
    return $mock
}
$failed=$false
try { Install-RuntimeNativeService $runtime $native 'C:\Program Files\RokoRAG' } catch { $failed=$_.Exception.Message.Contains('private keys') }
Assert $failed 'Account-bound identity migration was not rejected'
# Exercise task definition and credential handoff without registering a real task.
$script:taskDefinition = [pscustomobject]@{
    RegistrationInfo=[pscustomobject]@{Description=''}
    Principal=[pscustomobject]@{UserId='';LogonType=0;RunLevel=1}
    Settings=[pscustomobject]@{Enabled=$false;StartWhenAvailable=$false;DisallowStartIfOnBatteries=$true;
        StopIfGoingOnBatteries=$true;ExecutionTimeLimit='';MultipleInstances=0;RestartCount=0;RestartInterval=''}
    Triggers=[pscustomobject]@{}
    Actions=[pscustomobject]@{}
}
$script:action=[pscustomobject]@{Path='';Arguments='';WorkingDirectory=''}
$script:taskDefinition.Triggers | Add-Member ScriptMethod Create {
    param($Type) Assert ($Type -eq 8) 'Runtime task must start at boot'
}
$script:taskDefinition.Actions | Add-Member ScriptMethod Create { param($Type) return $script:action }
$script:folder=[pscustomobject]@{}
$script:folder | Add-Member ScriptMethod RegisterTaskDefinition {
    param($Name,$Definition,$Flags,$User,$Password,$LogonType,$Sddl)
    Assert ($User -eq $account -and $Password -eq 'test-only-not-a-real-password') 'Task credentials did not reach Windows API'
    Assert ($LogonType -eq 1 -and $Definition.Principal.RunLevel -eq 0) 'Task must use a non-elevated password logon'
    Assert ($Definition.Settings.ExecutionTimeLimit -eq 'PT0S') 'Runtime task must not expire'
    Assert (-not $script:action.Arguments.Contains('test-only')) 'Password leaked into task arguments'
    $task=[pscustomobject]@{}
    $task | Add-Member ScriptMethod Run { param($Arguments) $script:taskStarted=$true }
    return $task
}
$script:scheduler=[pscustomobject]@{}
$script:scheduler | Add-Member ScriptMethod Connect {}
$script:scheduler | Add-Member ScriptMethod GetFolder { param($Path) return $script:folder }
$script:scheduler | Add-Member ScriptMethod NewTask { param($Flags) return $script:taskDefinition }
function New-Object { param($ComObject) Assert ($ComObject -eq 'Schedule.Service') 'Unexpected COM object'; return $script:scheduler }
function Get-ScheduledTask { return @() }
function Grant-RuntimeLogon { param($Runtime,$Right) Assert ($Right -eq 'SeBatchLogonRight') 'Wrong task logon right' }
function Invoke-RuntimeWsl { param($Arguments) Assert ($Arguments[0] -eq '--list') 'Readiness must be read-only' }
$script:taskStarted=$false
Register-RuntimeWslTask $runtime 'Ubuntu-24.04' 'C:\Program Files\RokoRAG\releases\test'
Assert $script:taskStarted 'Runtime task was not started'
Assert ([RokoRuntimePipe]::Quote('a b') -eq '"a b"') 'Spaced argument quoting failed'
Assert ([RokoRuntimePipe]::Quote('C:\with space\') -eq '"C:\with space\\"') 'Trailing slash quoting failed'
Assert ([RokoRuntimePipe]::Quote('--list') -eq '--list') 'WSL options must not be quoted'
Assert ([RokoRuntimePipe]::Quote('--quiet') -eq '--quiet') 'WSL options must not be quoted'
Assert ([RokoRuntimePipe]::Quote('') -eq '""') 'Empty argument must be preserved'
$script:attempts = 0
function Invoke-RuntimeWsl {
    param($Arguments)
    $script:attempts++
    $failure = [Exception]::new('WSL command failed')
    $failure.Data['ExitCode'] = 127
    throw $failure
}
$failed=$false
try { Register-RuntimeWslTask $runtime 'Ubuntu-24.04' 'C:\Program Files\RokoRAG\releases\test' }
catch { $failed=$_.Exception.Data['ExitCode'] -eq 127 }
Assert ($failed -and $script:attempts -eq 1) 'A WSL command failure must stop rather than retry task startup'
$script:matching=$false; $script:managed=$false; $script:present=$true; $script:prompts=0
function Test-RuntimeNativeRelease { param($Executable,$BundleRoot) return $script:matching }
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_Service') {
        if ($script:managed) { return @{ProcessId=1234} }
        return $null
    }
    if ($script:present) { return @{ProcessId=1234;ExecutablePath=$native} }
}
function Stop-Process { throw 'Setup must not kill the running Agent' }
function Stop-Service { throw 'Setup must not stop the matching service' }
function Read-Host {
    param($Prompt)
    $script:prompts++
    # First retry deliberately leaves it running; second simulates manual stop.
    if ($script:prompts -eq 2) { $script:present=$false }
    return ''
}
Wait-RuntimeNativeTransition $runtime $native 'C:\bundle'
Assert ($script:prompts -eq 2) 'Old release must be rechecked until the administrator stops it'
$script:matching=$true; $script:managed=$true; $script:present=$true; $script:prompts=0
Wait-RuntimeNativeTransition $runtime $native 'C:\bundle'
Assert ($script:prompts -eq 0) 'Matching service should be reused without prompting or stopping'
$script:managed=$false
Wait-RuntimeNativeTransition $runtime $native 'C:\bundle'
Assert ($script:prompts -eq 2) 'Matching foreground Agent still needs a service transition'
$script:present=$true
function Read-Host { return 'q' }
$cancelled=$false
try { Wait-RuntimeNativeTransition $runtime $native 'C:\bundle' }
catch { $cancelled=$_.Exception.Data['SetupInputError'] -eq $true }
Assert $cancelled 'Cancelling the transition must exit cleanly'
$secret.Dispose()
Write-Host 'Runtime credential/service tests passed; no Windows configuration changed.'
