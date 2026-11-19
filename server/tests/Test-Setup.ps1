#requires -Version 5.1
# Check native prerequisite output and exit codes, then verify when setup requires
# the .NET runtime.
# Test helpers only: no prerequisite installers or system mutations are invoked.
$ErrorActionPreference = 'Stop'
$tokens = $null; $parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot '../scripts/setup/windows.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw ($parseErrors | Out-String) }
$helper = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-SetupCommand'
}, $true)
. ([scriptblock]::Create($helper.Extent.Text))
$output = Invoke-SetupCommand $env:ComSpec @('/d','/c','echo progress 1>&2 & echo ready & exit /b 0') 2>$null
if (($output | Out-String).Trim() -ne 'ready') { throw 'Successful native output was lost.' }
foreach ($expected in @(7,20)) {
    $failed = $false
    try { Invoke-SetupCommand $env:ComSpec @('/d','/c',"exit /b $expected") }
    catch {
        $failed = $true
        if ($_.Exception.Data['ExitCode'] -ne $expected) { throw 'Native exit status was lost.' }
    }
    if (-not $failed) { throw 'A failing prerequisite was accepted.' }
}
if ($ErrorActionPreference -ne 'Stop') { throw 'Error preference was not restored.' }
Write-Host 'Windows setup helper tests passed.'

# Evaluate the real prerequisite guard without running an installer.
$runtimeCheck = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.IfStatementAst] -and
    $node.Clauses[0].Item1.Extent.Text -like '*$needsNative*release.native.selfContained*'
}, $true)
if (-not $runtimeCheck) { throw 'Missing framework-dependent runtime prerequisite check.' }
$condition = [scriptblock]::Create($runtimeCheck.Clauses[0].Item1.Extent.Text)
foreach ($case in @(
    @{ Native = $true; Bundled = $true; SelfContained = $false; Expected = $true },
    @{ Native = $true; Bundled = $true; SelfContained = $true; Expected = $false },
    @{ Native = $true; Bundled = $false; SelfContained = $false; Expected = $true },
    @{ Native = $false; Bundled = $false; SelfContained = $false; Expected = $false }
)) {
    $needsNative = $case.Native
    $bundledNative = $case.Bundled
    $release = @{ native = @{ selfContained = $case.SelfContained } }
    if ((& $condition) -ne $case.Expected) { throw 'Incorrect Native runtime prerequisite decision.' }
}
Write-Host 'Native runtime prerequisite tests passed.'

foreach ($name in @('Get-SetupWslVersion', 'Confirm-SetupWslReadiness')) {
    $helper = $ast.Find({ param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    . ([scriptblock]::Create($helper.Extent.Text))
}
function Invoke-SetupCommand([string]$Program, [string[]]$Arguments) {
    if ($Arguments[0] -eq '--version') {
        if ($script:wslVersion -eq 'unsupported') { throw 'Unsupported option' }
        return "WSL version: $script:wslVersion`nKernel version: 6.6.0"
    }
    if ($Arguments[0] -ne '--update') { throw 'Unexpected WSL command' }
    $script:updates++
    if ($script:updateFails) { throw 'Update failed' }
    $script:wslVersion = '3.0.3.0'
}
function Read-Host([string]$Prompt) {
    $script:prompts++
    if ($script:answer -eq 'noninteractive') { throw 'No input available' }
    return $script:answer
}
foreach ($version in @('0.67.6', '2.6.0.0', '3.0.3.0')) {
    $script:wslVersion = $version; $script:updates = 0; $script:prompts = 0
    Confirm-SetupWslReadiness
    if ($script:updates -or $script:prompts) { throw 'Supported WSL was prompted or updated.' }
}
foreach ($version in @('0.60.0', 'unsupported', 'unparseable')) {
    foreach ($answer in @('', 'n', 'noninteractive', 'y', 'yes')) {
        $script:wslVersion = $version; $script:answer = $answer
        $script:updates = 0; $script:prompts = 0; $script:updateFails = $false
        $failed = $false
        try { Confirm-SetupWslReadiness } catch { $failed = $true }
        $approved = $answer -in @('y', 'yes')
        if ($script:updates -ne [int]$approved -or $failed -eq $approved) {
            throw "Incorrect WSL consent behavior: $version / $answer"
        }
    }
}
$script:wslVersion = '0.60.0'; $script:answer = 'y'; $script:updateFails = $true
$failed = $false
try { Confirm-SetupWslReadiness } catch { $failed = $true }
if (-not $failed) { throw 'A failed WSL update was accepted.' }
Write-Host 'WSL readiness and update consent tests passed.'
$helper = $ast.Find({ param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Select-SetupRole'
}, $true)
. ([scriptblock]::Create($helper.Extent.Text))
$selected = Select-SetupRole
if ($selected.Layout -ne 'two-machine' -or $selected.Role -ne 'native') { throw 'Protocol 2 must default to Windows Native only.' }
Write-Host 'Protocol 2 Native-only selection tests passed.'
