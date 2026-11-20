# Simulate Git, prompts, and suite reports to verify the pre-push review and test
# gating workflow.
# Run with Windows PowerShell 5.1 or PowerShell 7; no external suites required.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/pre-push.ps1')
function Assert($Value, $Message) { if (-not $Value) { throw $Message } }
$script:answers = [Collections.Generic.Queue[string]]::new()
$script:answers.Enqueue('invalid'); $script:answers.Enqueue('1')
function Read-Host { return $script:answers.Dequeue() }
Assert ((Select-TestCategory) -eq 'All') 'Menu must reject invalid input and select All'
$script:answers.Enqueue('0')
Assert ((Select-TestCategory) -eq '') 'Exit must not run tests'
$temporary = Join-Path ([IO.Path]::GetTempPath()) ('pre push tests ' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $temporary | Out-Null
$original = Get-Location
$old = $env:PIPELINE_TEST_DATABASE_URL
function git { if ($args -contains 'rev-parse') { 'test-baseline' } }
try {
    function Get-Command { return $null }
    $missing = $false
    try { Invoke-TestCategory 'Python' $temporary $temporary }
    catch { $missing = $_.Exception.Message -match 'Missing prerequisite: uv' }
    Remove-Item Function:Get-Command
    Assert $missing 'Missing tools must block the category'
    $env:PIPELINE_TEST_DATABASE_URL = 'do-not-use'
    $script:seen = @()
    function Invoke-TestCategory {
        param($Name,$Root,$Reports)
        Assert (-not $env:PIPELINE_TEST_DATABASE_URL) 'Inherited database setting leaked'
        $script:seen += $Name
        if ($Name -eq 'Postgres') {
            $error = [Exception]::new('simulated failure'); $error.Data['ExitCode'] = 7; throw $error
        }
    }
    Assert ((Invoke-PrePush $temporary 'All') -eq 1) 'All must fail when any category fails'
    Assert (($script:seen -join ',') -eq 'Python,Postgres,Native,Desktop,Launcher,Backups') 'Must continue independent categories'
    Assert ($env:PIPELINE_TEST_DATABASE_URL -eq 'do-not-use') 'Environment not restored'
    $summary = Get-ChildItem -LiteralPath $temporary -Filter summary.json -Recurse -Force | Select-Object -First 1
    $data = Get-Content $summary.FullName -Raw | ConvertFrom-Json
    Assert ($data.Results[1].ExitCode -eq 7) 'Underlying exit code lost'
    Assert ((Invoke-PrePush $temporary 'Python') -eq 0) 'Individual category should succeed'
    Assert ((Get-Location).Path -eq $original.Path) 'Working directory changed'
    # Exercise native command exit propagation and paths with spaces.
    $hostExe = (Get-Process -Id $PID).Path
    $caught = $false
    try { Invoke-TestCommand $hostExe @('-NoProfile','-Command','exit 9') $temporary (Join-Path $temporary 'failure.log') }
    catch { $caught = $_.Exception.Data['ExitCode'] -eq 9 }
    Assert $caught 'Native failure exit code lost'
    Assert ((Get-Location).Path -eq $original.Path) 'Failed command did not restore working directory'
    function Invoke-TestCategory { throw [System.OperationCanceledException]::new() }
    $cancelled = $false
    try { Invoke-PrePush $temporary 'All' | Out-Null }
    catch [System.OperationCanceledException] { $cancelled = $true }
    Assert $cancelled 'Cancellation must propagate instead of continuing categories'
    Assert ($env:PIPELINE_TEST_DATABASE_URL -eq 'do-not-use') 'Cancellation did not restore environment'
    Write-Host 'Pre-push wrapper tests passed.'
} finally {
    [Environment]::SetEnvironmentVariable('PIPELINE_TEST_DATABASE_URL',$old,'Process')
    $resolved = [IO.Path]::GetFullPath($temporary)
    if (-not $resolved.StartsWith([IO.Path]::GetTempPath(), [StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected temporary path' }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

# GitHub Actions propagates $LASTEXITCODE, which still holds the simulated failure.
exit 0
