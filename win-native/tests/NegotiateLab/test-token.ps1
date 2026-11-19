# Exercise token issuance against the configured Windows negotiation lab and check
# the service response.
# Run production Windows token integration locally without installing Native.
param(
    [Parameter(Mandatory)][string]$Certificate,
    [Parameter(Mandatory)][string]$PrivateKey,
    [switch]$SkipBuild
)
$ErrorActionPreference = 'Stop'
if (!$SkipBuild) { & (Join-Path $PSScriptRoot 'prepare.ps1') }
$artifacts = Join-Path $PSScriptRoot 'artifacts'
$receiver = $null
$previousLab = $env:ROKORAG_WINDOWS_AUTH_LAB
try {
    $arguments = @('--mode', 'token', '--certificate', ('"' + (Resolve-Path $Certificate).Path + '"'),
        '--key', ('"' + (Resolve-Path $PrivateKey).Path + '"'),
        '--fixtures', ('"' + (Join-Path $artifacts 'fixtures') + '"'))
    $receiver = Start-Process (Join-Path $artifacts 'receiver/NegotiateLab.exe') -ArgumentList $arguments `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $artifacts 'token-receiver.log') `
        -RedirectStandardError (Join-Path $artifacts 'token-receiver-error.log')
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    do {
        if ($receiver.HasExited) { throw 'Token receiver exited; see artifacts/token-receiver-error.log' }
        $socket = [Net.Sockets.TcpClient]::new()
        try { $socket.Connect('127.0.0.1', 17444); $ready = $true }
        catch { $ready = $false; Start-Sleep -Milliseconds 100 }
        finally { $socket.Dispose() }
    } until ($ready -or [DateTime]::UtcNow -gt $deadline)
    if (!$ready) { throw 'Receiver startup timed out' }
    Push-Location (Join-Path $PSScriptRoot '../../../clients/claude-desktop')
    try {
        $env:ROKORAG_WINDOWS_AUTH_LAB = '1'
        go test ./internal/windowsauth -run 'Test(NativeToken|MCPWindows)Integration' -count=1 -v
        if ($LASTEXITCODE) { throw 'Windows token integration failed' }
        go run ./cmd/proxy --url https://localhost:17444/mcp --check-auth
        if ($LASTEXITCODE) { throw 'Installer authentication probe failed' }
    } finally { Pop-Location }
} finally {
    $env:ROKORAG_WINDOWS_AUTH_LAB = $previousLab
    if ($receiver -and !$receiver.HasExited) { Stop-Process -Id $receiver.Id }
}
