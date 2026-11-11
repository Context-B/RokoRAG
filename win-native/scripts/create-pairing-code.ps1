[CmdletBinding()]
param(
    [string]$AgentEndpoint,
    [string]$ReplaceController,
    [ValidateRange(1, 65535)]
    [int]$ManagementPort = 7443,
    [switch]$NoCopyDialog,
    [switch]$PromptForAddress,
    [switch]$SetupConfirmed
)

$ErrorActionPreference = 'Stop'
function Stop-PairingInput {
    $failure = [Exception]::new('Setup cancelled. Existing pairing is unchanged.')
    $failure.Data['SetupInputError'] = $true
    throw $failure
}
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $ManagementPort |
    Where-Object { $_.LocalAddress -in @('127.0.0.1', '::1') } |
    Select-Object -ExpandProperty OwningProcess -Unique)
if ($listeners.Count -ne 1) {
    throw "Could not identify one local Native management listener on port $ManagementPort. Start the Agent or supply -ManagementPort."
}
$nativeProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($listeners[0])"
if (-not $nativeProcess -or [IO.Path]::GetFileName($nativeProcess.ExecutablePath) -ne 'RokoRAG.Agent.Host.exe') {
    throw "The listener on port $ManagementPort does not belong to a running RokoRAG Native Agent."
}
$executable = $nativeProcess.ExecutablePath
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "The running Agent executable was not found at $executable."
}
$statusText = & $executable --trust-status
if ($LASTEXITCODE -ne 0) { throw 'Could not read the current Native pairing.' }
$status = ($statusText -join "`n") | ConvertFrom-Json
$active = @($status.controllers | Where-Object { $_.active })
if (-not $AgentEndpoint -and -not $PromptForAddress) {
    if ($status.PSObject.Properties['last_pairing_endpoint']) {
        $AgentEndpoint = [string]$status.last_pairing_endpoint
    }
    if (-not $AgentEndpoint -and $active.Count -and $active[0].PSObject.Properties['endpoint']) {
        $AgentEndpoint = [string]$active[0].endpoint
    }
}
if (-not $AgentEndpoint -and -not $PromptForAddress) {
    Write-Host 'Native has no recorded URL. Suggesting this machine''s DNS hostname.'
    try {
        $detectedHost = [System.Net.Dns]::GetHostEntry([System.Net.Dns]::GetHostName()).HostName
        $AgentEndpoint = "https://${detectedHost}:7446"
    } catch {
        write-host 'Could not determine this Windows machine''s DNS hostname.'
    }
}
while ($true) {
    if (-not $AgentEndpoint) {
        try { $AgentEndpoint = (read-host 'Enter the Native HTTPS endpoint reachable from Docker (https://hostname:7446), or q to cancel').Trim() }
        catch { Stop-PairingInput }
        if ($AgentEndpoint -eq 'q') { Stop-PairingInput }
    }
    $endpointUri = $null
    if (-not [Uri]::TryCreate($AgentEndpoint, [UriKind]::Absolute, [ref]$endpointUri) -or
        $endpointUri.Scheme -ne 'https' -or -not $endpointUri.Host -or
        $endpointUri.UserInfo -or $endpointUri.AbsolutePath -ne '/' -or
        $endpointUri.Query -or $endpointUri.Fragment) {
        write-host 'Enter an HTTPS hostname or IP and port, without credentials, a path, or a query.'
        $AgentEndpoint = $null
        continue
    }
    write-host "Docker will connect to Native at: $AgentEndpoint"
    write-host 'This address will be embedded in the pairing code.'
    write-host 'The Docker machine must be able to resolve and reach this address; local detection does not verify that.'
    if ($SetupConfirmed) { break }
    $answer = read-host 'Use this address? [Y/n] (q to cancel)'
    if ($answer -eq 'q') { return }
    if ($answer -eq '' -or $answer -eq 'y') { break }
    if ($answer -eq 'n') { $AgentEndpoint = $null }
}
if ($active.Count -gt 0) {
    Write-Host 'Native is already paired. This code will authorize replacing that application.'
    Write-Host 'The existing pairing remains active until the new application successfully enrolls. Folder and chat settings are preserved.'
    if ($SetupConfirmed) {
        if ($ReplaceController -ne [string]$active[0].id) { throw 'The active pairing changed. Rerun setup before issuing a token.' }
    } elseif ((Read-Host 'Authorize replacement? [y/N]') -ne 'y') { return }
    $ReplaceController = [string]$active[0].id
}
$arguments = @('--create-pairing-code', '--agent-endpoint', $AgentEndpoint)
if ($ReplaceController) { $arguments += @('--replace-controller', $ReplaceController) }
Write-Host "Using the running Native Agent executable: $executable"
$pairingOutput = & $executable @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$pairingOutput | Write-Output
$pairingCode = @($pairingOutput | Where-Object { $_.Trim().StartsWith('rokorag-pair:v3:') }) | Select-Object -Last 1
if ($pairingCode -and -not $NoCopyDialog -and [Environment]::UserInteractive) {
    try {
        Add-Type -AssemblyName System.Windows.Forms
        $dialog = New-Object System.Windows.Forms.Form
        $dialog.Text = 'Copy Native pairing code'
        $dialog.Width = 700
        $dialog.Height = 260
        $dialog.StartPosition = 'CenterScreen'
        $instructions = New-Object System.Windows.Forms.Label
        $instructions.Text = 'Copy this code into Linux setup. It expires after 30 minutes.'
        $instructions.SetBounds(15, 15, 650, 30)
        $codeField = New-Object System.Windows.Forms.TextBox
        $codeField.Multiline = $true
        $codeField.ReadOnly = $true
        $codeField.ScrollBars = 'Vertical'
        $codeField.Text = $pairingCode.Trim()
        $codeField.SetBounds(15, 50, 650, 90)
        $copyButton = New-Object System.Windows.Forms.Button
        $copyButton.Text = 'Copy code'
        $copyButton.SetBounds(15, 155, 110, 30)
        $copyStatus = New-Object System.Windows.Forms.Label
        $copyStatus.SetBounds(140, 160, 400, 45)
        $copyButton.Add_Click({
            try { Set-Clipboard -Value $codeField.Text; $copyStatus.Text = 'Copied. Paste into Linux setup.' }
            catch { $codeField.Focus(); $codeField.SelectAll(); $copyStatus.Text = 'Press Ctrl+C to copy the selected code.' }
        })
        $dialog.Controls.AddRange(@($instructions, $codeField, $copyButton, $copyStatus))
        [void]$dialog.ShowDialog()
    } catch {
        Write-Warning 'Copy dialog unavailable. Select and copy the complete pairing code printed above.'
    } finally {
        if ($dialog) { $dialog.Dispose() }
        $pairingCode = $null
    }
}
