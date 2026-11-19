# Simulate WSL account setup to verify validation, readiness, and error handling
# without changing a distribution.
# Runs without elevation; only writes inside a unique temporary directory.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../scripts/setup/wsl-account.ps1')
function Assert($Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Assert-Throws([scriptblock]$Action) {
    $failed = $false
    try { & $Action } catch { $failed = $true }
    Assert $failed 'Expected failure'
}
$source = "# preserved`r`n[wsl2]`r`nnetworkingMode=nat`r`n[general]`r`ninstanceIdleTimeout=15000 # note`r`n[experimental]`r`nsparseVhd=true`r`n"
$result = Set-WslIdleTimeoutText $source
Assert ($result.Contains('instanceIdleTimeout=-1 # note')) 'Timeout/comment not preserved'
Assert ($result.Contains("[experimental]`r`nsparseVhd=true")) 'Other section changed'
Assert ((Set-WslIdleTimeoutText $result) -ceq $result) 'Merge is not idempotent'
Assert ((Set-WslIdleTimeoutText '[wsl2]') -match '\[general\]\r?\ninstanceIdleTimeout=-1') 'Missing section not added'
Assert ((Set-WslIdleTimeoutText "[general]`nother=value`n[wsl2]`nmemory=8GB") -match 'instanceIdleTimeout=-1\n\[wsl2\]') 'Wrong section insertion'
Assert-Throws { Set-WslIdleTimeoutText "[general]`n[general]" }
Assert-Throws { Set-WslIdleTimeoutText "[general]`ninstanceIdleTimeout=3`ninstanceIdleTimeout=4" }
$directory = Join-Path ([IO.Path]::GetTempPath()) ('rokorag-wsl-test-' + [guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($directory) | Out-Null
try {
    $account = @{ Name = 'test\runtime'; Profile = $directory; Sid = 'test' }
    $path = Join-Path $directory '.wslconfig'
    [IO.File]::WriteAllText($path, $source)
    function Read-Host { return 'n' }
    Assert-Throws { Confirm-WslIdleTimeout $account }
    Assert ([IO.File]::ReadAllText($path) -ceq $source) 'Declining modified configuration'
    function Read-Host { return 'y' }
    Assert (Confirm-WslIdleTimeout $account) 'Approved change did not report update'
    Assert (Test-Path (Join-Path $directory '.rokorag-wsl-restart-required')) 'Missing restart marker'
    Assert (@(Get-ChildItem -LiteralPath $directory -Force -Filter '*.rokorag-backup-*').Count -eq 1) 'Missing backup'
    Assert (-not (Confirm-WslIdleTimeout $account)) 'Unchanged configuration should not require update'
    $secondProfile = Join-Path $directory 'another-account'
    [IO.Directory]::CreateDirectory($secondProfile) | Out-Null
    Assert (Confirm-WslIdleTimeout @{ Name = 'test\another'; Profile = $secondProfile }) 'Missing configuration not created'
    Assert ([IO.File]::ReadAllText((Join-Path $secondProfile '.wslconfig')).Contains('instanceIdleTimeout=-1')) 'Wrong profile updated'
    function Invoke-SetupCommand { throw 'Shutdown should not be invoked after decline' }
    function Read-Host { return 'n' }
    Assert-Throws { Restart-SetupWsl }
    function Start-Sleep { }
    function Invoke-SetupCommand { return 'OtherDistro' }
    Assert-Throws { Test-WslIdleReadiness 'Ubuntu-24.04' }
    function Invoke-SetupCommand { return 'Ubuntu-24.04' }
    Test-WslIdleReadiness 'Ubuntu-24.04'
    Write-Host 'WSL account/configuration tests passed.'
} finally {
    # Only the explicitly created unique test directory is removed.
    Remove-Item -LiteralPath $directory -Recurse -Force
}
