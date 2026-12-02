#requires -Version 5.1
<#
.SYNOPSIS
Install Windows prerequisites and invoke deploy.py in the current user's session.
.EXAMPLE
.\scripts\setup\windows.ps1 -Layout one-machine -NativeApp C:\RokoRAG\Native\RokoRAG.Agent.Host.exe
.EXAMPLE
.\scripts\setup\windows.ps1 -Layout two-machine -Role native -PrerequisitesOnly
#>
[CmdletBinding()]
param(
    [ValidateSet('one-machine','two-machine')][string]$Layout,
    [ValidateSet('native','docker')][string]$Role,
    [string]$Distribution = 'Ubuntu-24.04',
    [string]$NativeApp,
    [Alias('runtime-account')][string]$RuntimeAccount,
    [string]$PreviousConfig,
    [string]$MigrationSource,
    [Alias('image-repository-prefix')][string]$ImageRepositoryPrefix,
    [switch]$PrerequisitesOnly,
    [string[]]$DeployArguments = @()
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$script:WslRuntimeSid = $null
$runtime = $null
function Invoke-SetupCommand([string]$Program, [string[]]$Arguments) {
    if ($Program -ieq 'wsl.exe' -and $script:WslRuntimeSid) {
        Invoke-RuntimeWsl $Arguments
        return
    }
    $command = Get-Command $Program -CommandType Application -ErrorAction Stop | Select-Object -First 1
    Write-Verbose "Running $Program"
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $saved = $ErrorActionPreference
    try {
        # PowerShell 5.1 must not interpret normal native stderr as failure.
        $ErrorActionPreference = 'Continue'
        & $command.Source @Arguments
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $saved
        Write-Verbose ("Finished {0} after {1:N1} seconds" -f $Program, $timer.Elapsed.TotalSeconds)
    }
    if ($code -ne 0) {
        $failure = New-Object System.Exception("$Program exited with code $code. Correct the reported problem and rerun setup.")
        $failure.Data['ExitCode'] = $code
        throw $failure
    }
}
function Assert-Administrator {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host ''
        Write-Host 'Setup needs administrator privileges to continue.' -ForegroundColor Yellow
        Write-Host 'Close this window and open PowerShell using "Run as administrator".'
        Write-Host 'Setup will ask separately which Windows account should run the application.'
        Write-Host 'Return to the extracted installation folder and rerun your setup command.'
        Write-Host ''
        exit 1
    }
}
function Select-SetupRole {
    Write-Host 'Installing Native on Windows. Run setup.sh on the Linux Docker host, then paste a pairing code.'
    return @{ Layout = 'two-machine'; Role = 'native' }
}
function Get-SetupWslVersion {
    try {
        $output = (Invoke-SetupCommand 'wsl.exe' @('--version') | Out-String).Replace([string][char]0, '')
        # First non-empty line is the WSL package version, not the kernel version.
        $line = @($output -split '\r?\n' | Where-Object { $_.Trim() }) | Select-Object -First 1
        if ($line -match '(?<![\d.])(\d+\.\d+\.\d+(?:\.\d+)?)(?![\d.])') {
            return [version]$Matches[1]
        }
    } catch { }
    return $null
}
function Confirm-SetupWslReadiness {
    # Microsoft's minimum for systemd support; WSL2 and systemd are checked separately below.
    $minimum = [version]'0.67.6'
    $installed = Get-SetupWslVersion
    if ($null -ne $installed -and $installed -ge $minimum) {
        Write-Host "WSL $installed supports systemd. Keeping the installed version."
        return
    }
    Write-Host "RokoRAG requires WSL version $minimum or later for systemd support."
    if ($null -eq $installed) {
        Write-Host 'Your installed WSL version could not be determined.'
    } else {
        Write-Host "You have WSL version $installed."
    }
    Write-Host 'Updating WSL affects this Windows machine and may affect other WSL workloads.'
    try { $answer = Read-Host 'Update WSL now? [y/N]' }
    catch { throw 'WSL update requires explicit approval. Run setup interactively or arrange a WSL update with your administrator.' }
    if ($answer -notmatch '^(?i:y|yes)$') {
        throw 'WSL was not updated. Verify or update WSL with your administrator, then rerun setup.'
    }
    Invoke-SetupCommand 'wsl.exe' @('--update')
    $installed = Get-SetupWslVersion
    if ($null -eq $installed -or $installed -lt $minimum) {
        throw 'WSL readiness could not be verified after the approved update. Follow its restart instructions, then rerun setup.'
    }
}
function Read-ReleaseBundle {
    $manifestPath = Join-Path $root 'release-manifest.json'
    if (-not (Test-Path $manifestPath) -and -not (Test-Path (Join-Path $root '.release-bundle'))) { return $null }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    if ($manifest.PSObject.Properties['artifact'] -and $manifest.artifact -ne 'native') {
        throw 'Use the rokorag-native-*-win-x64.zip release on Windows. The Docker artifact belongs on the Linux host.'
    }
    if ($manifest.schemaVersion -ne 1 -or $manifest.platform -ne 'linux/amd64') { throw 'Unsupported release manifest.' }
    if (-not $manifest.files.PSObject.Properties.Name) { throw 'Release manifest has no file checksums.' }
    foreach ($file in $manifest.files.PSObject.Properties) {
        $path = [IO.Path]::GetFullPath((Join-Path $root $file.Name))
        if (-not $path.StartsWith($root.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or
            -not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing or invalid release file: $($file.Name)" }
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $file.Value) { throw "Release file checksum mismatch: $($file.Name)" }
    }
    return $manifest
}
try {
    # Select the installation role before changing any machine prerequisites.
    if (-not $Layout) {
        if ($Role) { $Layout = 'two-machine' }
        else {
            $selection = Select-SetupRole
            $Layout = $selection.Layout
            if ($selection.Role) { $Role = $selection.Role }
        }
    }
    if ($Layout -ne 'two-machine' -or $Role -ne 'native') { throw 'Use Windows Native with a separate Linux Docker host. WSL evaluation support is deferred.' }
    $release = Read-ReleaseBundle
    if ($release -and -not $PrerequisitesOnly) {
        Assert-Administrator
        . (Join-Path $PSScriptRoot 'install-payload.ps1')
        $installedRoot = Install-ReleasePayload $root $release
        if ([IO.Path]::GetFullPath($installedRoot) -ne [IO.Path]::GetFullPath($root)) {
            $forward = @{} + $PSBoundParameters
            $forward['Layout'] = $Layout
            if ($Role) { $forward['Role'] = $Role }
            $forward['MigrationSource'] = $root
            & (Join-Path $installedRoot 'scripts/setup/windows.ps1') @forward
            exit $LASTEXITCODE
        }
    }
    $bundledNative = $false
    if ($release -and -not $NativeApp) {
        $relativeNative = $release.native.executable
        if ($release.native.runtime -ne 'win-x64' -or $release.native.selfContained -isnot [bool] -or
            $relativeNative -notin $release.files.PSObject.Properties.Name) { throw 'Invalid bundled Native artifact.' }
        $NativeApp = Join-Path $root $relativeNative
        $bundledNative = $true
    }
    if ($Layout -eq 'one-machine' -and $Role) { throw 'Omit -Role for one-machine installation.' }
    if ($Layout -eq 'two-machine' -and -not $Role) { throw 'Specify -Role native or -Role docker for two-machine installation.' }
    foreach ($argument in $DeployArguments) {
        if ($argument -match '^--(layout|role|config|native-app|native-runtime)(=|$)') {
            throw 'Use setup parameters for layout, role and NativeApp. Edit .local/setup/windows.json for deployment settings; do not override --config.'
        }
    }
    if ($NativeApp) { $NativeApp = [IO.Path]::GetFullPath($NativeApp) }
    $needsDocker = $Layout -eq 'one-machine' -or $Role -eq 'docker'
    $needsNative = $Layout -eq 'one-machine' -or $Role -eq 'native'
    Assert-Administrator
    . (Join-Path $PSScriptRoot 'wsl-account.ps1')
    . (Join-Path $PSScriptRoot 'runtime-account.ps1')
    $runtime = Initialize-RuntimeAccount $RuntimeAccount
    $RuntimeAccount = $runtime.Name
    Set-RuntimeDirectoryAccess $root $runtime.Sid
    if ($needsDocker) { throw 'Protocol 3 currently supports Native on Windows and Docker on a separate Linux host. Select Native only. WSL evaluation is deferred.' }
    if (-not $needsDocker -and $DeployArguments.Count -gt 0) {
        throw 'Native-only setup does not accept deploy.py arguments. Run the Native executable with --create-pairing-code after setup to export a pairing code.'
    }
    if (-not $PrerequisitesOnly) {
        if ($needsNative -and (-not $release -or -not $bundledNative)) {
            throw 'Windows service installation requires the verified Native executable in a release bundle. Omit -nativeapp and use the complete release ZIP.'
        }
        if ($needsNative -and (-not $NativeApp -or -not (Test-Path -LiteralPath $NativeApp -PathType Leaf))) {
            throw 'Supply -NativeApp with the compiled Native executable from your installation bundle. Setup does not install Go or the .NET SDK.'
        }
        if ($needsDocker -and -not $release -and -not (Test-Path (Join-Path $root 'deployment/swarm/bin/linux-amd64/manifest.json'))) {
            throw 'Use the complete release bundle with its compiled launcher, or run -PrerequisitesOnly.'
        }
    }
    if ($needsDocker) {
        Assert-Administrator
        Write-Host 'Checking Windows virtualization and WSL prerequisites...'
        $computer = Get-CimInstance Win32_ComputerSystem
        $processors = @(Get-CimInstance Win32_Processor)
        if (-not $computer.HypervisorPresent -and -not ($processors.VirtualizationFirmwareEnabled -contains $true)) {
            throw 'Enable hardware virtualization in firmware. For a Hyper-V VM, enable nested virtualization on its host before retrying.'
        }
        $restart = $false
        foreach ($featureName in @('Microsoft-Windows-Subsystem-Linux','VirtualMachinePlatform')) {
            $feature = Get-WindowsOptionalFeature -Online -FeatureName $featureName
            if ($feature.State -eq 'EnablePending') { $restart = $true; continue }
            if ($feature.State -ne 'Enabled') {
                $enabled = Enable-WindowsOptionalFeature -Online -FeatureName $featureName -All -NoRestart
                $restart = $restart -or $enabled.RestartNeeded -or $feature.State -eq 'EnablePending'
            }
        }
        if ($restart) { Write-Host 'Restart Windows, then rerun this same command.'; exit 3010 }
        if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
            throw 'wsl.exe is unavailable. Apply Windows updates and restart; see https://learn.microsoft.com/windows/wsl/install'
        }
        Confirm-SetupWslReadiness
        Register-RuntimeWslTask $runtime $Distribution $root
        $null = Confirm-WslIdleTimeout $runtime
        $restartMarker = Join-Path $runtime.Profile '.rokorag-wsl-restart-required'
        if (Test-Path -LiteralPath $restartMarker) {
            Restart-SetupWsl
            Remove-Item -LiteralPath $restartMarker
        }
        $names = ((Invoke-SetupCommand 'wsl.exe' @('--list','--quiet') | Out-String).Replace([string][char]0, '') -split '\r?\n') | ForEach-Object { $_.Trim() }
        if ($Distribution -notin $names) {
            Write-Host "Distribution $Distribution is not registered to $RuntimeAccount. Existing distributions owned by other accounts will not be changed."
            if ((Read-Host 'Install a new distribution for this account? [y/N]') -notmatch '^(?i:y|yes)$') { throw 'No distribution was installed.' }
            Invoke-SetupCommand 'wsl.exe' @('--set-default-version','2')
            Invoke-SetupCommand 'wsl.exe' @('--install','--distribution',$Distribution,'--no-launch')
        }
        # Root commands avoid interactive distro OOBE. Configure a locked Linux
        # service user (not a copy of the Windows account/password).
        $provision = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'wsl-provision.sh')).Replace("`r`n","`n")
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($provision))
        $provisionOutput = (Invoke-SetupCommand 'wsl.exe' @('-d',$Distribution,'-u','root','--exec','bash','-c',("echo " + $encoded + " | base64 -d | bash")) | Out-String)
        if ($provisionOutput -match 'ROKORAG_RESTART_REQUIRED') {
            Write-Host "Systemd/user configuration changed in $Distribution. Restarting this distribution interrupts its workloads."
            if ((Read-Host 'Restart the selected distribution now? [y/N]') -notmatch '^(?i:y|yes)$') { throw 'Restart the selected distribution before continuing setup.' }
            Invoke-SetupCommand 'wsl.exe' @('--terminate',$Distribution)
        }
        $kernel = (Invoke-SetupCommand 'wsl.exe' @('-d',$Distribution,'--exec','uname','-r') | Out-String).Trim()
        if ($kernel -notmatch '(?i)wsl2') { throw "The selected distribution must use WSL2. Run: wsl --set-version $Distribution 2" }
        $linuxUser = (Invoke-SetupCommand 'wsl.exe' @('-d',$Distribution,'--exec','id','-un') | Out-String).Trim()
        if (-not $linuxUser -or $linuxUser -eq 'root') { throw "Launch wsl -d $Distribution and configure a non-root default user first." }
        $engineScript = (Invoke-SetupCommand 'wsl.exe' @('-d',$Distribution,'--exec','wslpath','-a',(Join-Path $PSScriptRoot 'linux-engine.sh')) | Out-String).Trim()
        # Convert CRLF when the bundle was unpacked or checked out on Windows.
        foreach ($name in 'linux-engine.sh', 'unix-common.sh') {
            $path = Join-Path $PSScriptRoot $name
            $text = [IO.File]::ReadAllText($path).Replace("`r`n", "`n")
            [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
        }
        Write-Host "Preparing Docker inside WSL ($Distribution)..."
        try { Invoke-SetupCommand 'wsl.exe' @('-d',$Distribution,'-u','root','--exec','bash',$engineScript,$linuxUser) }
        catch {
            if ($_.Exception.Data['ExitCode'] -ne 20) { throw }
            Write-Host 'Linux group membership changed; new WSL commands will use the updated groups.'
        }
        $dockerArgs = @('-d',$Distribution,'--exec','env','-u','DOCKER_CONTEXT','-u','DOCKER_HOST','-u','DOCKER_TLS_VERIFY','-u','DOCKER_CERT_PATH','docker','--host','unix:///var/run/docker.sock')
        Write-Host 'Checking Docker access from your WSL account...'
        $engine = (Invoke-SetupCommand 'wsl.exe' ($dockerArgs + @('info','--format','{{.OSType}}/{{.Architecture}}')) | Out-String).Trim()
        if ($engine -notin @('linux/x86_64','linux/amd64')) { throw "Unsupported engine: $engine. The current bundle requires linux/amd64." }
        Test-WslIdleReadiness $Distribution
    }
    if ($needsDocker) {
    Write-Host 'Preparing uv and Python 3.13...'
    $env:PATH = (Join-Path $env:USERPROFILE '.local\bin') + ';' + $env:PATH
    if (-not (Get-Command uv.exe -ErrorAction SilentlyContinue)) {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $download = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N') + '.ps1')
        try {
            Invoke-WebRequest -UseBasicParsing -Uri 'https://astral.sh/uv/install.ps1' -OutFile $download
            Invoke-SetupCommand 'powershell.exe' @('-NoProfile','-ExecutionPolicy','Bypass','-File',$download)
        } finally { if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download } }
    }
    Invoke-SetupCommand 'uv.exe' @('python','install','3.13')
    }
    if ($needsNative -and (-not $bundledNative -or -not $release.native.selfContained)) {
        # The Windows service needs a machine-wide runtime, not a developer's private SDK.
        $runtimeDirectory = Join-Path $env:ProgramFiles 'dotnet'
        $dotnet = Join-Path $runtimeDirectory 'dotnet.exe'
        $env:DOTNET_ROOT = $runtimeDirectory
        $runtimes = if (Test-Path -LiteralPath $dotnet -PathType Leaf) {
            Invoke-SetupCommand $dotnet @('--list-runtimes')
        }
        $runtimeRelease = $null
        # Microsoft's standalone ASP.NET Core installer omits the base runtime and host.
        foreach ($component in 'runtime','aspnetcore-runtime') {
            $framework = if ($component -eq 'runtime') { 'Microsoft.NETCore.App' } else { 'Microsoft.AspNetCore.App' }
            # Runtime inventory lines begin with the framework name followed by its version.
            $pattern = '^' + [regex]::Escape($framework) + ' 10\.'
            if ($runtimes -match $pattern) { continue }
            Assert-Administrator
            if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'This Native installation currently requires x64 Windows PowerShell.' }
            if (-not $runtimeRelease) {
                $metadata = Invoke-RestMethod -Uri 'https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json'
                $runtimeRelease = @($metadata.releases | Where-Object { $_.'release-version' -eq $metadata.'latest-release' })[0]
            }
            Write-Host "Installing $framework 10 for x64 Windows..."
            $installer = @($runtimeRelease.$component.files | Where-Object { $_.rid -eq 'win-x64' -and $_.name -like '*.exe' })
            if ($installer.Count -ne 1 -or $installer[0].hash -notmatch '^[a-fA-F0-9]{128}$' -or $installer[0].url -notlike 'https://*') {
                throw "Could not resolve a verified $framework 10 installer from Microsoft release metadata."
            }
            $download = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N') + '.exe')
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $installer[0].url -OutFile $download
                if ((Get-FileHash -LiteralPath $download -Algorithm SHA512).Hash -ne $installer[0].hash) { throw '.NET installer checksum mismatch.' }
                if ((Get-AuthenticodeSignature -LiteralPath $download).Status -ne 'Valid') { throw '.NET installer signature is not valid.' }
                $installation = Start-Process -FilePath $download -ArgumentList @('/install','/quiet','/norestart') -WindowStyle Hidden -Wait -PassThru
                if ($installation.ExitCode -eq 3010) { Write-Host 'Restart Windows, then rerun setup.'; exit 3010 }
                if ($installation.ExitCode -ne 0) { throw ".NET runtime installation failed: $($installation.ExitCode)" }
            } finally { if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download } }
            if (-not (Test-Path -LiteralPath $dotnet -PathType Leaf)) {
                throw "The $framework installer completed but the machine-wide .NET host is missing at $dotnet."
            }
            $runtimes = Invoke-SetupCommand $dotnet @('--list-runtimes')
            if (-not ($runtimes -match $pattern)) {
                throw "The $framework installer completed but $dotnet does not list $framework 10.x."
            }
        }
        if ($runtimeRelease) { $env:PATH = $runtimeDirectory + ';' + $env:PATH }
    }
    if ($PrerequisitesOnly) { Write-Host 'Prerequisites ready.'; Show-RuntimePasswordNotice; exit 0 }
    if ($needsNative) {
        Assert-Administrator
        . (Join-Path $PSScriptRoot 'native-firewall.ps1')
        . (Join-Path $PSScriptRoot 'native-payload.ps1')
        # Release files remain immutable; the Windows service uses a stable copy.
        $NativeApp = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG\Native\RokoRAG.Agent.Host.exe'
        Write-Host 'Verifying and starting Native (startup may take up to 60 seconds)...'
        $nativeReady = (Install-RuntimeNativeService $runtime $NativeApp $root) -ne $false
        if (-not $nativeReady) {
            Write-Warning 'Windows service installation completed. Audit readiness requires administrator attention before Native can start and pairing can proceed. Correct the audit configuration and rerun setup.'
            return
        }
        Write-Host 'Native is ready.'
    }
    if (-not $needsDocker) {
        Remove-LegacyReleases $root
        Write-Host 'Native is running. No WSL, Docker, Python or uv setup was needed.'
        Write-Host 'Windows installation is ready. Checking existing Docker application pairings...'
        $pairingScript = Join-Path $root 'scripts/create-pairing-code.ps1'
        . (Join-Path $PSScriptRoot 'native-pairing.ps1')
        Show-NativePairingSetup $NativeApp $pairingScript
        Write-Host ''
        Write-Host 'Windows installation completed successfully.' -ForegroundColor Green
        Write-Host 'Native Agent is running.'
        Write-Host ''
        Write-Host 'Next: extract the Docker release tar archive on the Linux machine and run sudo ./setup.sh.'
        Write-Host 'Paste the pairing code when prompted. Existing installations reuse their saved pairing.'
        exit 0
    }
    Push-Location $root
    try {
        Write-Host 'Installing deployment dependencies...'
        Invoke-SetupCommand 'uv.exe' @('sync','--frozen','--python','3.13')
        $python = Join-Path $root '.venv/Scripts/python.exe'
        $config = if ($release) { Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\installations\rokorag\settings.json' } else { Join-Path $root '.local/setup/windows.json' }
        $deploy = @('scripts/deploy.py','install','--layout',$Layout)
        if ($Role) { $deploy += @('--role',$Role) }
        if ($NativeApp) { $deploy += @('--native-app',([IO.Path]::GetFullPath($NativeApp))) }
        if ($needsNative) { $deploy += @('--native-runtime','windows-service') }
        if ($needsDocker) {
            Invoke-SetupCommand $python @('-c','from pathlib import Path; from scripts.deployment.launcher_artifact import load_launcher; load_launcher(Path.cwd())')
            $config = if ($release) { Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\installations\rokorag\settings.json' } else { Join-Path $root '.local/setup/windows.json' }
            if ($release) {
                $migration = @('-m','scripts.setup.install_state',$config,'default',$Distribution,'--runtime-sid',$runtime.Sid)
                if ($MigrationSource) { $migration += @('--source',$MigrationSource) }
                if ($PreviousConfig) { $migration += @('--previous-config',$PreviousConfig) }
                Invoke-SetupCommand $python $migration
            } else {
                Invoke-SetupCommand $python @('scripts/setup/target_config.py',$config,'default',$Distribution)
                Invoke-SetupCommand $python @('-m','scripts.setup.runtime_wsl','--configure',$config,'--sid',$runtime.Sid)
            }
            & $python -m scripts.setup.public_urls $config
            if ($LASTEXITCODE -ne 0) { throw 'Public service address configuration failed.' }
            Set-RuntimeDirectoryAccess (Split-Path -Parent $config) $runtime.Sid
            $deploy += @('--config',$config)
            if ($ImageRepositoryPrefix) {
                Invoke-SetupCommand $python @('-m','scripts.setup.image_repository',$config,$ImageRepositoryPrefix)
            }
        }
        # Preserve deploy.py's exit code; no automatic retries of pairing or installation.
        $ErrorActionPreference = 'Continue'
        Write-Host 'Starting application deployment...'
        & $python @deploy @DeployArguments
        $deploymentExitCode = $LASTEXITCODE
        if ($deploymentExitCode -eq 0) { Show-RuntimePasswordNotice }
        exit $deploymentExitCode
    } finally { Pop-Location }
} catch {
    if ($_.Exception.Data['SetupInputError']) {
        Write-Host $_.Exception.Message -ForegroundColor Yellow
        exit 1
    }
    Write-Error $_ -ErrorAction Continue
    if ($_.Exception.Data['ExitCode'] -eq 20) {
        Write-Host "Complete the Linux instructions above. For a WSL restart, close its work and run: wsl --terminate $Distribution . Then rerun setup."
        exit 20
    }
    exit 1
} finally {
    if ($runtime -and $runtime.Credential) {
        $runtime.Credential.Password.Dispose()
        $runtime.Remove('Credential')
    }
}
