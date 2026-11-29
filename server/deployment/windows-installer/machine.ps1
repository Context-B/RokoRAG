# Elevated operations for Windows Setup. Installed under Program Files by the Native MSI.
[CmdletBinding()]
param([ValidatePattern('^RokoRAG\.Setup\.[0-9a-f]{32}$')][string]$Pipe, [uint32]$ClientProcess)

$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class RokoSetupPipe {
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetNamedPipeServerProcessId(System.IntPtr pipe, out uint server);
}
'@
$stream = [IO.Pipes.NamedPipeClientStream]::new('.', $Pipe, [IO.Pipes.PipeDirection]::InOut,
    [IO.Pipes.PipeOptions]::None, [Security.Principal.TokenImpersonationLevel]::Identification)
$stream.Connect(20000)
$server = [uint32]0
if (-not [RokoSetupPipe]::GetNamedPipeServerProcessId($stream.SafePipeHandle.DangerousGetHandle(), [ref]$server) -or $server -ne $ClientProcess) {
    $stream.Dispose()
    throw 'The setup process could not be authenticated.'
}
$reader = [IO.StreamReader]::new($stream)
$writer = [IO.StreamWriter]::new($stream, [Text.UTF8Encoding]::new($false))
$writer.AutoFlush = $true
$trusted = Join-Path $PSScriptRoot 'native-release'
$native = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG\Native\RokoRAG.Agent.Host.exe'
. (Join-Path $PSScriptRoot 'setup\wsl-account.ps1')
. (Join-Path $PSScriptRoot 'setup\runtime-account.ps1')
. (Join-Path $PSScriptRoot 'setup\native-payload.ps1')
. (Join-Path $PSScriptRoot 'native-upgrade.ps1')

function Invoke-NativeRegistration([string[]]$Arguments) {
    # Only the trusted release's executable can communicate with the provisioned service.
    if (-not (Test-RuntimeNativeRelease $native $trusted)) { throw 'The installed Native release could not be verified.' }
    $response = & $native @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'Native could not verify the pairing request. Check that Native is running and retry.' }
    return ($response -join "`n")
}

function Install-NativeForSetup($Request) {
    $service = Get-ManagedNative
    if ($service) {
        $pending = Join-Path $nativeRecovery 'first-run.pending'
        if ((Test-Path -LiteralPath $pending) -or !(Test-RuntimeNativeRelease $native $trusted)) {
            if ($Request.replaceNative -ne $true) { throw 'Approve the Native update before setup can continue.' }
            if (Test-Path -LiteralPath $pending) {
                $null = Restore-NativeUpgrade ([IO.File]::ReadAllText($pending))
                Remove-Item -LiteralPath $pending
            }
            if (!(Test-RuntimeNativeRelease $native $trusted)) {
                $id = [Guid]::NewGuid()
                $null = Get-RecoveryPath $id
                New-Item -ItemType Directory -Path $nativeRecovery -Force | Out-Null
                [IO.File]::WriteAllText($pending, $id.ToString())
                try { $status = Invoke-NativeUpgrade $id }
                catch {
                    $failure = $_.Exception.Message
                    try { $null = Restore-NativeUpgrade $id }
                    catch { throw "Native update failed: $failure Native recovery also failed: $($_.Exception.Message)" }
                    Remove-Item -LiteralPath $pending
                    throw "Native update failed. The previous Native service was restored. $failure"
                }
                Remove-Item -LiteralPath $pending
                return $status
            }
        }
        return Start-VerifiedNative
    } else {
        if (Get-Process -Name 'RokoRAG.Agent.Host' -ErrorAction SilentlyContinue) { throw 'Close the running Native application before retrying setup.' }
        if (-not $Request.account -or -not $Request.password) { throw 'Enter the password for the Windows file access account.' }
        $secret = ConvertTo-SecureString ([string]$Request.password) -AsPlainText -Force
        try {
            $account = Read-RuntimeAccountName $Request.account
            $runtime = Initialize-RuntimeAccount $account -Credential ([PSCredential]::new($account, $secret)) -NonInteractive -CreateLocal:($Request.createLocal -eq $true)
            if ((Install-RuntimeNativeService $runtime $native $trusted -LocalOnly) -eq $false) {
                throw 'Native audit readiness requires administrator attention.'
            }
        } finally { $secret.Dispose(); $Request.password = $null }
    }
    # Service Control Manager can report Running before the registration pipe opens.
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        try { return (Invoke-NativeRegistration @('--trust-status') | ConvertFrom-Json) }
        catch { if ([DateTime]::UtcNow -ge $deadline) { throw }; Start-Sleep -Seconds 1 }
    } while ($true)
}

function Update-WslForSetup {
    $restart = $false
    foreach ($featureName in 'Microsoft-Windows-Subsystem-Linux','VirtualMachinePlatform') {
        $feature = Get-WindowsOptionalFeature -Online -FeatureName $featureName
        if ($feature.State -eq 'EnablePending') { $restart = $true }
        elseif ($feature.State -ne 'Enabled') {
            $result = Enable-WindowsOptionalFeature -Online -FeatureName $featureName -All -NoRestart
            if ($result.RestartNeeded) { $restart = $true }
        }
    }
    if ($restart) { return @{ restart=$true } }
    $reported = ((& (Join-Path $env:SystemRoot 'System32\wsl.exe') --version 2>$null) -join "`n").Replace("`0", '')
    $installed = [regex]::Match($reported, '\d+\.\d+\.\d+(?:\.\d+)?').Value
    if ($installed -and [version]$installed -ge [version]'3.0.5' -and (Test-Path (Join-Path $env:ProgramFiles 'WSL\wslc.exe'))) {
        return @{ restart=$false }
    }
    # Fetch only the stable x64 MSI from Microsoft's official WSL release channel.
    $release = Invoke-RestMethod 'https://api.github.com/repos/microsoft/WSL/releases/latest' -TimeoutSec 30
    $assets = @($release.assets | Where-Object { $_.name -match '^wsl\.\d+\.\d+\.\d+\.\d+\.x64\.msi$' })
    if ($release.prerelease -or $assets.Count -ne 1 -or $assets[0].digest -notmatch '^sha256:[0-9a-f]{64}$') { throw 'Microsoft WSL did not publish a verifiable x64 installer.' }
    $asset = $assets[0]
    if ([string]$asset.browser_download_url -notmatch '^https://github\.com/microsoft/WSL/releases/download/[^/]+/wsl\.[0-9.]+\.x64\.msi$') { throw 'The WSL download address is invalid.' }
    $directory = Join-Path $PSScriptRoot ('download-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $directory | Out-Null
    $file = Join-Path $directory 'wsl.msi'
    try {
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $file -UseBasicParsing -TimeoutSec 900
        $signature = Get-AuthenticodeSignature -LiteralPath $file
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $asset.digest.Substring(7) -or
            $signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)(?:CN|O)=Microsoft Corporation(,|$)') {
            throw 'The WSL installer did not pass Microsoft signature and checksum verification.'
        }
        $result = Start-Process (Join-Path $env:SystemRoot 'System32\msiexec.exe') -ArgumentList @('/i',('"' + $file + '"'),'/quiet','/norestart') -Wait -PassThru -WindowStyle Hidden
        if ($result.ExitCode -notin 0,3010,1641) { throw "Windows could not install WSL (status $($result.ExitCode))." }
        return @{ restart=($result.ExitCode -ne 0) }
    } finally {
        if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file -Force }
        Remove-Item -LiteralPath $directory -Force
    }
}

try {
    while ($null -ne ($line = $reader.ReadLine())) {
        $request = $null
        try {
            $request = ConvertFrom-Json -InputObject $line
            # A machine-wide service can be addressed by more than one user.
            $mutex = [Threading.Mutex]::new($false, 'Global\RokoRAG.NativeSetup')
            $acquired = $false
            try {
                try { $acquired = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $acquired = $true }
                if (!$acquired) { throw 'Another Windows setup operation is in progress.' }
                $coordinated = Join-Path $nativeRecovery 'update.pending'
                if (Test-Path -LiteralPath $coordinated) {
                    $pendingId = [guid]([IO.File]::ReadAllText($coordinated))
                    if ($request.operation -notin 'native-restore','native-commit' -or [guid]$request.id -ne $pendingId) {
                        throw 'A coordinated RokoRAG update is using Native. Resume that update before changing the service.'
                    }
                }
                $result = switch ($request.operation) {
                    'prerequisites' { Update-WslForSetup; break }
                    'native-inspect' {
                        $service = Get-ManagedNative
                        $update = $service -and ((Test-Path -LiteralPath (Join-Path $nativeRecovery 'first-run.pending')) -or !(Test-RuntimeNativeRelease $native $trusted))
                        @{ update=[bool]$update }; break
                    }
                    'native-upgrade-check' {
                        if (Test-Path -LiteralPath (Join-Path $nativeRecovery 'first-run.pending')) {
                            throw 'Resume the interrupted Native setup before starting an application update.'
                        }
                        $service = Get-ManagedNative
                        if (!$service) { throw 'The installed Native service is missing. Repair Native before updating RokoRAG.' }
                        $null = Assert-NativeUpdateReady $service
                        # Package maintenance can leave Native stopped. The approved broker
                        # can start the verified service and wait for its registration pipe.
                        if ((Get-ActiveController (Start-VerifiedNative)) -ne ([guid]$request.controller).ToString()) {
                            throw 'Native is paired to a different installation. Reconnect the current deployment before updating.'
                        }
                        @{ ready=$true }; break
                    }
                    'native-upgrade' {
                        if ((Get-ActiveController (Read-NativeTrust)) -ne ([guid]$request.controller).ToString()) {
                            throw 'The active Native pairing changed while Setup prepared the update.'
                        }
                        $null = Get-RecoveryPath $request.id
                        New-Item -ItemType Directory -Path $nativeRecovery -Force | Out-Null
                        [IO.File]::WriteAllText($coordinated, ([guid]$request.id).ToString())
                        Invoke-NativeUpgrade $request.id; break
                    }
                    'native-restore' {
                        if (Test-Path -LiteralPath $coordinated) { $null = Restore-NativeUpgrade $request.id }
                        @{ ready=$true }; break
                    }
                    'native-commit' {
                        if (Test-Path -LiteralPath $coordinated) { Remove-Item -LiteralPath $coordinated }
                        @{ ready=$true }; break
                    }
                    'native' { Install-NativeForSetup $request; break }
                    'pair' {
                        # The Native authority rechecks the exact controller selected by the evaluator.
                        $args = @('--create-pairing-code', '--agent-endpoint', 'https://127.0.0.1:7446')
                        if ($request.controller) { $args += @('--replace-controller', ([guid]$request.controller).ToString()) }
                        $code = @((Invoke-NativeRegistration $args) -split '\r?\n' | Where-Object { $_ -match '^rokorag-pair:v3:\S+$' })[0]
                        if (-not $code) { throw 'Native did not issue a pairing code. Check the current pairing and retry.' }
                        @{ code=$code }; break
                    }
                    default { throw 'Unsupported Windows setup operation.' }
                }
            } finally {
                if ($acquired) { $mutex.ReleaseMutex() }
                $mutex.Dispose()
            }
            $writer.WriteLine((@{ok=$true;result=$result} | ConvertTo-Json -Compress -Depth 12))
        } catch {
            # Failures from Windows operations are returned only to the authenticated wizard.
            $writer.WriteLine((@{ok=$false;message=$_.Exception.Message} | ConvertTo-Json -Compress))
        } finally { $line = $null; $request = $null; $result = $null; $code = $null }
    }
} finally { $writer.Dispose(); $reader.Dispose(); $stream.Dispose() }
