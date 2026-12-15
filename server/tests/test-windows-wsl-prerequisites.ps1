#requires -Version 5.1
# Exercise the elevated helper's restart decisions without opening a pipe,
# changing Windows features, downloading WSL or requesting a real reboot.
$ErrorActionPreference = 'Stop'
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot '../deployment/windows-installer/machine.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$helper = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Update-WslForSetup'
}, $true)
. ([scriptblock]::Create($helper.Extent.Text))

function Get-WindowsOptionalFeature {
    param([switch]$Online, $FeatureName)
    return @{ State = $script:features[$FeatureName] }
}
function Enable-WindowsOptionalFeature {
    param([switch]$Online, $FeatureName, [switch]$All, [switch]$NoRestart)
    if (!$NoRestart -or $script:features[$FeatureName] -ne 'Disabled') { throw "Unexpected feature change: $FeatureName" }
    $script:features[$FeatureName] = 'Enabled'
    return @{ RestartNeeded = $script:restartNeeded }
}
function Invoke-RestMethod { throw 'Reached WSL package lookup' }
function Test-Path { return $false }
function Get-Service {
    param($Name, $ErrorAction)
    if ($Name -ne 'vmcompute') { throw "Unexpected service check: $Name" }
    if ($script:registered) { return @{ Status = 'Stopped' } }
}

$request = @{ reportProgress = $true }
$writer = [IO.StringWriter]::new()
foreach ($case in @(
    @('Enabled', 'Disabled', $false, 'VirtualMachinePlatform'),
    @('Enabled', 'EnablePending', $false, 'VirtualMachinePlatform'),
    @('Disabled', 'Enabled', $true, 'Microsoft-Windows-Subsystem-Linux')
)) {
    $features = @{ 'Microsoft-Windows-Subsystem-Linux' = $case[0]; VirtualMachinePlatform = $case[1] }
    $restartNeeded = $case[2]
    $result = Update-WslForSetup
    if (!$result.restart -or !$result.reason.Contains($case[3])) { throw "Missing restart for $($case[3])" }
}
# Reproduce the VM where both features were enabled but only WslService existed.
$features = @{ 'Microsoft-Windows-Subsystem-Linux' = 'Enabled'; VirtualMachinePlatform = 'Enabled' }
$registered = $false
$result = Update-WslForSetup
if (!$result.restart -or !$result.reason.Contains('vmcompute')) { throw 'Missing Host Compute restart prompt.' }
$request.resumingPrerequisites = $true
try {
    Update-WslForSetup
    throw 'Repeated a restart without diagnosing the missing service.'
} catch {
    if (!$_.Exception.Message.Contains('vmcompute) is still missing after restart')) { throw }
}
# A service registered for on-demand startup must not cause a restart loop.
$registered = $true
try {
    Update-WslForSetup
    throw 'Setup did not advance after restart.'
} catch {
    if ($_.Exception.Message -ne 'Reached WSL package lookup') { throw }
}
Write-Output 'WSL feature restart and resume checks passed.'
