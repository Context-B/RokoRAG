# Simulate Native registration and operator input to check pairing prompts and retry
# behavior.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/setup/native-pairing.ps1')
function fake-native { $global:LASTEXITCODE = 0; return $script:statusJson }
function fake-code {
    param($AgentEndpoint, [switch]$PromptForAddress, [switch]$SetupConfirmed, $ReplaceController, [switch]$NoCopyDialog)
    if (-not $SetupConfirmed) { throw 'Token issuance was not confirmed.' }
    if (-not $NoCopyDialog) { throw 'Setup must not block on a modal copy dialog.' }
    $script:created++
    $script:endpoint = $AgentEndpoint
    $script:promptAddress = [bool]$PromptForAddress
    $global:LASTEXITCODE = 0
}
function Read-Host {
    param($Prompt)
    if (-not $script:firstPrompt) { $script:firstPrompt = $Prompt }
    if (-not $script:answers.Count) { throw 'End of input' }
    return $script:answers.Dequeue()
}
foreach ($case in @(
    @{answers=@('n','n'); created=0},
    @{answers=@('',''); created=0},
    @{answers=@('n','y'); created=1; endpoint='https://native.example:7446'},
    @{answers=@('y'); created=1; promptAddress=$true},
    @{answers=@('q'); created=0; cancel=$true},
    @{answers=@('n','q'); created=0; cancel=$true},
    @{answers=@(); created=0; cancel=$true},
    @{answers=@('invalid','n','n'); created=0},
    @{answers=@('n','y'); created=1; legacy=$true; useSuggestion=$true},
    @{answers=@('','y'); created=1; fresh=$true; useSuggestion=$true},
    @{answers=@('n','n'); created=0; legacy=$true},
    @{answers=@('y'); created=1; fresh=$true; promptAddress=$true},
    @{answers=@(); created=0; invalid=$true})) {
    $script:statusJson = '{"controllers":[{"id":"existing","active":true,"endpoint":"https://native.example:7446"}]}'
    if ($case.legacy) { $script:statusJson = '{"controllers":[{"id":"existing","active":true}]}' }
    if ($case.fresh) { $script:statusJson = '{"controllers":[]}' }
    if ($case.invalid) { $script:statusJson = '{}' }
    $script:answers = [Collections.Generic.Queue[string]]::new()
    foreach ($answer in $case.answers) { $script:answers.Enqueue($answer) }
    $script:created = 0; $script:endpoint = $null; $script:promptAddress = $false
    $cancelled = $false
    $script:firstPrompt = ''
    try { Show-NativePairingSetup 'fake-native' 'fake-code' }
    catch {
        if (-not $_.Exception.Data['SetupInputError']) { throw }
        $cancelled = $true
    }
    if ($cancelled -ne [bool]$case.cancel) { throw 'Unexpected cancellation behavior.' }
    if ($script:answers.Count) { throw 'Setup exited before processing the next menu choice.' }
    if (-not $case.invalid) {
        if ($script:firstPrompt -notmatch 'Change this URL \((https://[^/\s)]+:7446)\)') { throw 'The first choice must show the URL.' }
        $shown = $Matches[1]
        if (-not ($case.fresh -or $case.legacy) -and $shown -ne 'https://native.example:7446') { throw 'Expected the recorded URL.' }
        if ($case.useSuggestion) { $case.endpoint = $shown }
    }
    if ($script:created -ne $case.created -or $script:endpoint -ne $case.endpoint -or $script:promptAddress -ne [bool]$case.promptAddress) {
        throw 'Incorrect pairing action or address.'
    }
}
Write-Output 'Native pairing setup tests passed.'
