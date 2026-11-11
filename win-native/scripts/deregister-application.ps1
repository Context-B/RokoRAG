# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

<#
.SYNOPSIS
Disconnects the paired Docker application without deleting application data.
.DESCRIPTION
Run elevated on the Windows Native host. Native must be running; Docker need
not be reachable. Displays the controller and requires explicit confirmation.
#>
[CmdletBinding()]
param(
    [int]$ManagementPort = 7443,
    [Guid]$ControllerId = [Guid]::Empty,
    [string]$NativeApp
)
$ErrorActionPreference = 'Stop'
$principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    write-host 'De-registration requires administrator access.' -ForegroundColor Yellow
    write-host 'Open PowerShell as Administrator and rerun this command. No application was deregistered.'
    exit 1
}
if (-not $NativeApp) {
    $listener = @(get-nettcpconnection -state listen -localport $ManagementPort -ErrorAction SilentlyContinue | select-object -expandproperty OwningProcess -unique)
    if ($listener.Count -ne 1) {
        write-host "Could not identify one Native management listener on port $ManagementPort." -ForegroundColor Yellow
        write-host 'Start Native or specify -ManagementPort. No application was deregistered.'
        exit 1
    }
    $NativeApp = (get-ciminstance Win32_Process -filter "ProcessId=$($listener[0])").ExecutablePath
}
if ([string]::IsNullOrWhiteSpace($NativeApp)) {
    write-host 'Windows did not provide the running Native executable path.' -ForegroundColor Yellow
    write-host 'Rerun elevated with -NativeApp pointing to RokoRAG.Agent.Host.exe. No application was deregistered.'
    exit 1
}
if ([IO.Path]::GetFileName($NativeApp) -ne 'RokoRAG.Agent.Host.exe' -or
    -not (test-path -LiteralPath $NativeApp -PathType Leaf)) {
    write-host "Native executable could not be verified: $NativeApp" -ForegroundColor Yellow
    write-host 'Specify -NativeApp with the running RokoRAG.Agent.Host.exe path. No application was deregistered.'
    exit 1
}
$statusOutput = & $NativeApp --trust-status
if ($LASTEXITCODE -ne 0) { throw 'Could not read Native pairing status. No application was deregistered.' }
try { $status = ($statusOutput -join "`n") | convertfrom-json }
catch { throw 'Native returned invalid pairing status. No application was deregistered.' }
$controllers = @($status.controllers | where-object { $_.active -eq $true })
if ($controllers.Count -eq 0) {
    write-host 'No active Docker applications are paired with this Native Agent.'
    return
}
if ($ControllerId -eq [Guid]::Empty) {
    if ($controllers.Count -eq 1) {
        $ControllerId = [Guid]$controllers[0].id
        write-host 'One Docker application is currently paired with this Native Agent.'
    } else {
        write-host 'Paired Docker applications:'
        for ($index = 0; $index -lt $controllers.Count; $index++) {
            write-host ("  {0}. Application {1}" -f ($index + 1), $controllers[$index].id)
        }
        do {
            $choice = read-host 'Choose an application number, or enter q to cancel'
            if ($choice -eq 'q') { return }
            $number = 0
            $valid = [int]::TryParse($choice, [ref]$number) -and $number -ge 1 -and $number -le $controllers.Count
            if (-not $valid) { write-host 'Enter one of the application numbers shown above.' }
        } until ($valid)
        $ControllerId = [Guid]$controllers[$number - 1].id
    }
} elseif (-not ($controllers | where-object { [Guid]$_.id -eq $ControllerId })) {
    throw 'The specified application is not actively paired. No application was deregistered.'
}
write-host "Selected application: $ControllerId"
write-host 'Deregistering disconnects this application and its workloads from Native.'
write-host 'Indexed data and Docker volumes will not be deleted. Reconnecting requires a new pairing code.'
if ((read-host 'Are you sure you want to deregister this application? [y/N]') -ne 'y') {
    write-host 'Cancelled. The application remains paired.'
    return
}
& $NativeApp --revoke-controller $ControllerId.ToString()
if ($LASTEXITCODE -ne 0) { throw 'Native could not deregister the application. Check Native status before retrying.' }
write-host 'Application deregistered.'
