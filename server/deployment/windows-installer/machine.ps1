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

# Keep release evidence with the SCM service when the original MSI is retired.
function Save-NativeReleaseReceipt {
    $key = 'HKLM:\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent'
    if ((Get-ItemProperty -LiteralPath $key).RokoRAGProvisioner -eq 'WSLC') {
        New-ItemProperty -LiteralPath $key -Name RokoRAGReleaseSha256 -PropertyType String -Force -Value (Get-FileHash -LiteralPath $native).Hash | Out-Null
    }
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
        $status = Start-VerifiedNative
        Save-NativeReleaseReceipt
        return $status
    } else {
        if (Get-Process -Name 'RokoRAG.Agent.Host' -ErrorAction SilentlyContinue) { throw 'Close the running Native application before retrying setup.' }
        if (-not $Request.account -or -not $Request.password) { throw 'Enter the password for the Windows file access account.' }
        $secret = ConvertTo-SecureString ([string]$Request.password) -AsPlainText -Force
        try {
            $account = Read-RuntimeAccountName $Request.account
            $runtime = Initialize-RuntimeAccount $account -Credential ([PSCredential]::new($account, $secret)) -NonInteractive -TrackInstallerOwnership -CreateLocal:($Request.createLocal -eq $true)
            if ((Install-RuntimeNativeService $runtime $native $trusted -LocalOnly) -eq $false) {
                throw 'Native audit readiness requires administrator attention.'
            }
            # Only tag services created here. Reusing an independently installed
            # service must not turn it into a WSLC-owned uninstall target.
            New-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent' -Name RokoRAGProvisioner -Value 'WSLC' -PropertyType String -Force | Out-Null
            Save-NativeReleaseReceipt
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
    # Older wizard builds expect exactly one reply. Stream stages only on request.
    function Report-Stage([string]$Message) {
        if ($request.reportProgress) {
            $writer.WriteLine((@{progress=$Message} | ConvertTo-Json -Compress))
        }
    }
    $pendingFeatures = @()
    foreach ($featureName in 'Microsoft-Windows-Subsystem-Linux','VirtualMachinePlatform') {
        Report-Stage "Checking Windows feature $featureName"
        $feature = Get-WindowsOptionalFeature -Online -FeatureName $featureName
        Report-Stage "Windows feature $featureName is $($feature.State)"
        if ($feature.State -eq 'EnablePending') { $pendingFeatures += $featureName }
        elseif ($feature.State -ne 'Enabled') {
            Report-Stage "Enabling Windows feature $featureName"
            $result = Enable-WindowsOptionalFeature -Online -FeatureName $featureName -All -NoRestart
            # The WSLC SDK requires a reboot after adding Virtual Machine Platform.
            # DISM can finish staging it before the host compute service is available.
            if ($result.RestartNeeded -or $featureName -eq 'VirtualMachinePlatform') {
                $pendingFeatures += $featureName
            }
        }
    }
    if ($pendingFeatures.Count) {
        return @{ restart=$true; reason="Windows must restart to finish enabling $($pendingFeatures -join ' and '). Setup will check the WSL version after sign-in." }
    }
    # A staged Virtual Machine Platform can report Enabled before its service
    # is registered. A stopped service is fine: Windows starts it on demand.
    Report-Stage 'Checking the Windows Host Compute Service (vmcompute)'
    if (!(Get-Service -Name vmcompute -ErrorAction SilentlyContinue)) {
        if ($request.resumingPrerequisites) {
            throw 'Virtual Machine Platform is enabled, but the Windows Host Compute Service (vmcompute) is still missing after restart. Save diagnostics and check the Windows feature installation before retrying.'
        }
        return @{ restart=$true; reason='Virtual Machine Platform is enabled, but Windows has not registered the Host Compute Service (vmcompute). Restart Windows so Setup can check again.' }
    }
    if (Test-Path (Join-Path $env:ProgramFiles 'WSL\wslc.exe')) {
        # Legacy WSL can emit an update prompt on stderr. In Windows PowerShell
        # that can terminate the version probe before the verified MSI fallback.
        $reported = ''
        Report-Stage 'Checking the installed WSL version'
        try {
            $output = & (Join-Path $env:SystemRoot 'System32\wsl.exe') --version 2>$null
            if ($LASTEXITCODE -eq 0) { $reported = ($output -join "`n").Replace("`0", '') }
        } catch [System.Management.Automation.RemoteException] { }
        $installed = [regex]::Match($reported, '\d+\.\d+\.\d+(?:\.\d+)?').Value
        if ($installed -and [version]$installed -ge [version]'3.0.5') { return @{ restart=$false } }
    }
    # Fetch only the stable x64 MSI from Microsoft's official WSL release channel.
    Report-Stage 'Looking up the Microsoft WSL release'
    $release = Invoke-RestMethod 'https://api.github.com/repos/microsoft/WSL/releases/latest' -TimeoutSec 30
    $assets = @($release.assets | Where-Object { $_.name -match '^wsl\.\d+\.\d+\.\d+\.\d+\.x64\.msi$' })
    if ($release.prerelease -or $assets.Count -ne 1 -or $assets[0].digest -notmatch '^sha256:[0-9a-f]{64}$') { throw 'Microsoft WSL did not publish a verifiable x64 installer.' }
    $asset = $assets[0]
    if ([string]$asset.browser_download_url -notmatch '^https://github\.com/microsoft/WSL/releases/download/[^/]+/wsl\.[0-9.]+\.x64\.msi$') { throw 'The WSL download address is invalid.' }
    $directory = Join-Path $PSScriptRoot ('download-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $directory | Out-Null
    $file = Join-Path $directory 'wsl.msi'
    try {
        Report-Stage "Downloading $($asset.name)"
        # Windows PowerShell 5.1 otherwise renders transfer progress in a hidden console.
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $file -UseBasicParsing -TimeoutSec 900
        Report-Stage 'Verifying the WSL installer signature and checksum'
        $signature = Get-AuthenticodeSignature -LiteralPath $file
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $asset.digest.Substring(7) -or
            $signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|,\s*)(?:CN|O)=Microsoft Corporation(,|$)') {
            throw 'The WSL installer did not pass Microsoft signature and checksum verification.'
        }
        Report-Stage 'Running the Microsoft WSL installer'
        # Start-Process -Wait also waits for descendants. A service started by
        # the package can outlive setup; the MSI client's exit code is the result.
        $result = Start-Process (Join-Path $env:SystemRoot 'System32\msiexec.exe') -ArgumentList @('/i',('"' + $file + '"'),'/quiet','/norestart') -PassThru -WindowStyle Hidden
        $result.WaitForExit()
        if ($result.ExitCode -notin 0,3010,1641) { throw "Windows could not install WSL (status $($result.ExitCode))." }
        if ($result.ExitCode -eq 0) { return @{ restart=$false } }
        return @{ restart=$true; reason="The Microsoft WSL installer reported that Windows needs to restart (exit code $($result.ExitCode))." }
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
                    'register-deployment' {
                        $owner = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Context B\RokoRAG\Installer').AccountSid
                        $caller = Invoke-CimMethod -InputObject (Get-CimInstance Win32_Process -Filter "ProcessId=$ClientProcess") -MethodName GetOwnerSid
                        if ($caller.ReturnValue -ne 0 -or $caller.Sid -ne $owner) { throw 'Deployment registration requires the installation account.' }
                        $profile = (Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$owner").ProfileImagePath
                        $vendor = Join-Path $profile 'AppData\Local\RokoRAG'
                        $disk = [IO.Path]::GetFullPath([string]$request.disk)
                        if ($disk -notmatch '^[a-z]:\\' -or [IO.Path]::GetFileName($disk) -ine 'rokorag') { throw 'Expected a local RokoRAG disk directory.' }
                        $key = [Microsoft.Win32.Registry]::LocalMachine.CreateSubKey('SOFTWARE\Context B\RokoRAG\DeploymentRemoval')
                        try {
                            if ($key.GetValue('Removing')) { throw 'Finish uninstall before configuring the deployment.' }
                            if ($key.GetValue('Disk') -ine $disk -and $disk -ine (Join-Path $vendor 'wsl\rokorag')) {
                                Add-Type -AssemblyName System.Windows.Forms
                                if ([Windows.Forms.MessageBox]::Show("Register this WSLC disk directory for setup and uninstall?`n$disk",
                                    'Confirm custom storage', 'OKCancel', 'Question', 'Button2') -ne 'OK') { throw 'Custom storage was not approved.' }
                            }
                            $key.SetValue('AccountSid', $owner)
                            $key.SetValue('Vendor', $vendor)
                            $key.SetValue('Disk', $disk)
                            if ($request.controller) {
                                $controller = ([guid]$request.controller).ToString()
                                if ((Get-ActiveController (Start-VerifiedNative)) -ne $controller) { throw 'Native pairing changed.' }
                                $key.SetValue('Controller', $controller)
                            }
                        } finally { $key.Dispose() }
                        @{ registered=$true }; break
                    }
                    'prerequisites' { Update-WslForSetup; break }
                    'native-inspect' {
                        $service = Get-ManagedNative
                        $update = $service -and ((Test-Path -LiteralPath (Join-Path $nativeRecovery 'first-run.pending')) -or !(Test-RuntimeNativeRelease $native $trusted))
                        @{ update=[bool]$update }; break
                    }
                    'native-reload-roots' {
                        $controller = ([guid]$request.controller).ToString()
                        if ((Get-ActiveController (Start-VerifiedNative)) -ne $controller) {
                            throw 'Native is paired to another installation.'
                        }
                        # Root revisions live in PostgreSQL. Restart the paired
                        # agent so its in-memory revision can accept the restored snapshot.
                        Stop-ManagedNative
                        if ((Get-ActiveController (Start-VerifiedNative)) -ne $controller) {
                            throw 'Native pairing changed while reloading the restored folders.'
                        }
                        @{ ready=$true }; break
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
