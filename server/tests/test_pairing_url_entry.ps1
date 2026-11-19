# Simulate the local Native Agent and verify that setup handles an entered pairing
# URL.
$ErrorActionPreference = 'Stop'
function Get-NetTCPConnection { [pscustomobject]@{ LocalAddress='127.0.0.1'; OwningProcess=123 } }
function Get-CimInstance { [pscustomobject]@{ ExecutablePath='RokoRAG.Agent.Host.exe' } }
function Test-Path { return $true }
function RokoRAG.Agent.Host.exe {
    $global:LASTEXITCODE = 0
    if ($args[0] -eq '--trust-status') { return $global:pairingTestStatus }
    $global:pairingTestIssued = @($args)
    return 'rokorag-pair:v3:test'
}
function Read-Host {
    param($Prompt)
    if (-not $global:pairingTestAnswers.Count) { throw "Unexpected prompt: $Prompt" }
    return $global:pairingTestAnswers.Dequeue()
}
$global:pairingTestStatus = '{"controllers":[{"id":"existing","active":true}]}'
foreach ($cancel in @($false, $true)) {
    $global:pairingTestAnswers = [Collections.Generic.Queue[string]]::new()
    if ($cancel) { $global:pairingTestAnswers.Enqueue('q') }
    else {
        $global:pairingTestAnswers.Enqueue('http://invalid')
        $global:pairingTestAnswers.Enqueue('https://192.168.13.151:7446')
    }
    $global:pairingTestIssued = @()
    try {
        & "$PSScriptRoot/../../win-native/scripts/create-pairing-code.ps1" -PromptForAddress -SetupConfirmed -ReplaceController existing -NoCopyDialog
        if ($cancel) { throw 'Cancellation was ignored.' }
    } catch {
        if (-not $cancel -or -not $_.Exception.Data['SetupInputError']) { throw }
    }
    if ($cancel) {
        if ($global:pairingTestIssued.Count) { throw 'Cancellation issued a token.' }
    } elseif (($global:pairingTestIssued -join ' ') -ne '--create-pairing-code --agent-endpoint https://192.168.13.151:7446 --replace-controller existing') {
        throw 'Wrong endpoint or replacement passed to Native.'
    }
}
foreach ($status in @(
    '{"last_pairing_endpoint":"https://192.168.13.151:7446","controllers":[{"id":"existing","active":true,"endpoint":"https://old.example:7446"}]}',
    '{"controllers":[{"id":"existing","active":true,"endpoint":"https://192.168.13.151:7446"}]}'
)) {
    $global:pairingTestStatus = $status
    $global:pairingTestAnswers = [Collections.Generic.Queue[string]]::new()
    $global:pairingTestAnswers.Enqueue('') # Accept the saved URL.
    $global:pairingTestAnswers.Enqueue('y') # Authorize a replacement token.
    $global:pairingTestIssued = @()
    & "$PSScriptRoot/../../win-native/scripts/create-pairing-code.ps1" -NoCopyDialog
    if (($global:pairingTestIssued -join ' ') -ne '--create-pairing-code --agent-endpoint https://192.168.13.151:7446 --replace-controller existing') {
        throw 'Standalone token creation did not reuse the saved URL.'
    }
}
Write-Output 'Pairing URL entry tests passed.'
