# Exercise new TLS connections, concurrency, and repeated authenticated requests.
# Start the receiver separately, possibly as a different Windows account.
param(
    [string]$Url = 'https://localhost:17443/identity',
    [string]$ExpectedSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value,
    [string]$Spn = '',
    [switch]$ExpectFailure
)
$ErrorActionPreference = 'Stop'
$probe = Join-Path $PSScriptRoot 'artifacts/negotiate-probe.exe'
$options = @('--url', $Url, '--expect-sid', $ExpectedSid, '--repeat', '3')
if ($Spn) { $options += @('--spn', $Spn) }
foreach ($parallel in @(1, 4, 1)) {
    & $probe @options --parallel $parallel
    $failed = $LASTEXITCODE -ne 0
    if ($ExpectFailure) {
        if (!$failed) { throw 'Unexpected authentication success' }
        Write-Host 'Probe failed as expected; inspect the error to distinguish authentication rejection from transport failure.'
    } elseif ($failed) { throw 'Identity/ACL probe failed' }
}
if (!$ExpectFailure) {
    # The receiver deliberately rejects SYSTEM identities; this SID must never pass.
    & $probe --url $Url --expect-sid S-1-5-18
    if ($LASTEXITCODE -ne 1) { throw 'Wrong expected SID was not rejected' }
}
