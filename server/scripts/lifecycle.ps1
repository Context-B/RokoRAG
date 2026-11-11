[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidateSet('start','stop','restart','reset')][string]$Action)
$ErrorActionPreference = 'Stop'
try {
    if ($Action -eq 'reset') {
        throw 'Factory reset deletes Docker application data. Run reset.sh on the Linux Docker host. Native identity is not deleted by this command.'
    }
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Open PowerShell as Administrator to control the installed Native service.'
    }
    $service = Get-Service -Name RokoRAGNativeAgent -ErrorAction SilentlyContinue
    if (-not $service) { throw 'The Native service is not installed. Run setup first.' }
    Write-Host "$Action Native Agent service..."
    switch ($Action) {
        start { Start-Service -InputObject $service }
        stop { Stop-Service -InputObject $service }
        restart { Restart-Service -InputObject $service }
    }
    $desired = if ($Action -eq 'stop') { 'Stopped' } else { 'Running' }
    $service.WaitForStatus($desired, [TimeSpan]::FromSeconds(60))
    Write-Host "Native Agent service: $desired."
    exit 0
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Yellow
    exit 1
}
