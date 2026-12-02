# Query the running Native authority rather than inferring trust from local files.
function Show-NativePairingSetup([string]$NativeApp, [string]$PairingScript) {
    try {
        $output = & $NativeApp --trust-status
        if ($LASTEXITCODE -ne 0) { throw 'Trust status query failed.' }
        $status = ($output -join "`n") | ConvertFrom-Json
        if (-not $status -or -not $status.PSObject.Properties['controllers']) { throw 'Invalid trust status.' }
        foreach ($controller in @($status.controllers)) {
            if ($null -eq $controller -or $controller.active -isnot [bool] -or -not $controller.id) { throw 'Invalid controller status.' }
        }
        $active = @($status.controllers | Where-Object { $_.active })
    } catch {
        Write-Host 'Could not verify the current pairing status. Existing pairing has not been changed.' -ForegroundColor Yellow
        return
    }
    $address = ''
    if ($status.PSObject.Properties['last_pairing_endpoint']) { $address = [string]$status.last_pairing_endpoint }
    if (-not $address -and $active.Count -and $active[0].PSObject.Properties['endpoint']) {
        $address = [string]$active[0].endpoint
    }
    if ($address) {
        Write-Host "Last Native URL recorded for Linux: $address"
        Write-Host 'Linux may have changed this address independently.'
    } else {
        try { $dnsName = [System.Net.Dns]::GetHostEntry([System.Net.Dns]::GetHostName()).HostName }
        catch { $dnsName = [System.Net.Dns]::GetHostName() }
        $address = "https://${dnsName}:7446"
        Write-Host "Native has no recorded URL. Suggested URL for Linux: $address"
        Write-Host 'Use this address only if the Linux host can resolve and reach it.'
    }
    $change = Read-NativeSetupChoice "Change this URL ($address)? [y/N] (q to cancel)"
    if (-not $change) {
        if (-not (Read-NativeSetupChoice 'Issue a new pairing token? [y/N] (q to cancel)')) { return }
    }
    $parameters = @{ SetupConfirmed = $true; NoCopyDialog = $true }
    if ($active.Count) { $parameters.ReplaceController = [string]$active[0].id }
    if ($change) {
        $parameters.PromptForAddress = $true
    } else {
        $parameters.AgentEndpoint = $address
    }
    Write-Host 'The token will authorize pairing at this URL. An existing pairing remains active until Linux uses the token.'
    & $PairingScript @parameters
    if ($LASTEXITCODE -ne 0) { throw 'Pairing code generation failed. Native remains installed; rerun setup to retry.' }
}

function Read-NativeSetupChoice([string]$Prompt) {
    while ($true) {
        try { $answer = (Read-Host $Prompt).Trim() } catch { $answer = 'q' }
        if ($answer -eq 'q') {
            $failure = [Exception]::new('Setup cancelled. Existing pairing is unchanged.')
            $failure.Data['SetupInputError'] = $true
            throw $failure
        }
        if ($answer -match '^(?i:y|yes)$') { return $true }
        if ($answer -match '^(?i:n|no)?$') { return $false }
        Write-Host 'Enter y, n, or q.'
    }
}
