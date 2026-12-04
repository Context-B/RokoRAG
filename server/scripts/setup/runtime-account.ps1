# Functions only. This module must be called from the elevated installation session.
. (Join-Path $PSScriptRoot 'native-audit.ps1')
function Read-RuntimeAccountName([string]$Account) {
    $interactive = [string]::IsNullOrWhiteSpace($Account)
    $defaultAccount = ''
    if ($interactive) {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        try { $defaultAccount = $identity.Name } finally { $identity.Dispose() }
        Write-Host 'Choose the Windows account that will run RokoRAG.'
        Write-Host "Press Enter to use $defaultAccount (the account running setup), or enter another account."
        Write-Host 'For a local account, enter .\username (for example .\rokorag). For a domain account, enter DOMAIN\username.'
        Write-Host 'A missing local account can be created after confirmation. Enter q to cancel.'
    }
    while ($true) {
        if ($interactive) {
            try { $Account = Read-Host "Windows runtime account [$defaultAccount]" }
            catch {
                $failure = [Exception]::new('Account selection requires interactive input. Rerun setup in an interactive administrator shell.')
                $failure.Data['SetupInputError'] = $true
                throw $failure
            }
        }
        $Account = ([string]$Account).Trim()
        if ($interactive -and -not $Account) { $Account = $defaultAccount }
        if ($interactive -and $Account -ieq 'q') {
            $failure = [Exception]::new('Setup cancelled. No runtime account was selected.')
            $failure.Data['SetupInputError'] = $true
            throw $failure
        }
        if ($Account -match '^[^\\/\s]+\\[^\\/]+$' -and
            -not [string]::IsNullOrWhiteSpace($Account.Split('\',2)[1]) -and -not $Account.EndsWith('$')) {
            if ($Account.StartsWith('.\')) { $Account = $env:COMPUTERNAME + $Account.Substring(1) }
            return $Account
        }
        $message = if (-not $Account) { 'The current account could not be detected. Enter a runtime account explicitly.' }
                   elseif ($Account.EndsWith('$')) { 'Managed service accounts are not supported yet. Choose an ordinary local or domain account.' }
                   else { 'Use .\username for a local account or DOMAIN\username for a domain account.' }
        if (-not $interactive) {
            $failure = [Exception]::new($message)
            $failure.Data['SetupInputError'] = $true
            throw $failure
        }
        Write-Host $message -ForegroundColor Yellow
    }
}

function Initialize-RuntimeAccount([string]$Account, [PSCredential]$Credential, [switch]$NonInteractive, [switch]$CreateLocal, [switch]$TrackInstallerOwnership) {
    Show-RuntimePasswordNotice
    $Account = Read-RuntimeAccountName $Account
    if (-not $Credential -and -not $NonInteractive) {
        $Credential = Get-Credential -UserName $Account -Message 'Runtime account password. Used only in memory to provision Windows service/task logons.'
    }
    if (-not $credential -or $credential.UserName -ine $Account) { throw 'Enter credentials for the selected runtime account.' }
    $parts = $Account.Split('\',2)
    try { $sid = ([Security.Principal.NTAccount]$Account).Translate([Security.Principal.SecurityIdentifier]) }
    catch [Security.Principal.IdentityNotMappedException] {
        if ($parts[0] -ine $env:COMPUTERNAME) { throw 'The domain account could not be resolved. Ask your domain administrator to provision it.' }
        if ($NonInteractive) {
            if (-not $CreateLocal) { throw 'This local account does not exist. Choose an existing account or allow setup to create it.' }
        } elseif ((Read-Host "Create local runtime account $Account (without administrator membership)? [y/N]") -notmatch '^(?i:y|yes)$') {
            throw 'Runtime account was not created.'
        }
        $created = New-LocalUser -Name $parts[1] -Password $credential.Password -Description 'RokoRAG runtime account' -ErrorAction Stop
        if ($TrackInstallerOwnership) {
            $record = [Microsoft.Win32.Registry]::LocalMachine.CreateSubKey("SOFTWARE\Context B\RokoRAG\NativeOwnership\$($created.SID.Value)")
            try { $record.SetValue('CreatedAccount', 1) } finally { $record.Dispose() }
        }
        Add-LocalGroupMember -Group (Get-LocalGroup -SID 'S-1-5-32-545').Name -Member $parts[1] -ErrorAction Stop
        $sid = ([Security.Principal.NTAccount]$Account).Translate([Security.Principal.SecurityIdentifier])
    }
    if (-not ('RokoRuntimeSecurity' -as [type])) { Add-Type -Path (Join-Path $PSScriptRoot 'runtime-security.cs') }
    [RokoRuntimeSecurity]::Validate($parts[1],$parts[0],$credential.Password)
    $profileKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$($sid.Value)"
    if (-not (Test-Path -LiteralPath $profileKey)) { $null = [RokoRuntimeSecurity]::EnsureProfile($sid.Value,$parts[1]) }
    $profile = [Environment]::ExpandEnvironmentVariables((Get-ItemProperty -LiteralPath $profileKey -ErrorAction Stop).ProfileImagePath)
    if (-not [IO.Directory]::Exists($profile)) { throw 'Windows did not initialize the runtime profile.' }
    return @{ Name=$Account; Sid=$sid.Value; Profile=$profile; Credential=$credential; TrackInstallerOwnership=$TrackInstallerOwnership.IsPresent }
}

function Grant-RuntimeLogon($Runtime, [string]$Right) {
    $sid = [Security.Principal.SecurityIdentifier]$Runtime.Sid
    $bytes = New-Object byte[] $sid.BinaryLength
    $sid.GetBinaryForm($bytes,0)
    if ($Runtime.TrackInstallerOwnership -and ![RokoRuntimeSecurity]::HasRight($bytes,$Right)) {
        $record = [Microsoft.Win32.Registry]::LocalMachine.CreateSubKey("SOFTWARE\Context B\RokoRAG\NativeOwnership\$($sid.Value)")
        try { $record.SetValue($Right, 1) } finally { $record.Dispose() }
    }
    [RokoRuntimeSecurity]::GrantRight($bytes,$Right)
}

function Set-RuntimeDirectoryAccess([string]$Path, [string]$Sid, [string]$Rights = 'ReadAndExecute') {
    if ((Get-Item -LiteralPath $Path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Linked runtime directory is not supported: $Path" }
    $acl = Get-Acl -LiteralPath $Path
    $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]$Sid,$Rights,'ContainerInherit,ObjectInherit','None','Allow')
    $acl.SetAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Register-RuntimeWslTask($Runtime, [string]$Distribution, [string]$BundleRoot) {
    if ($Distribution -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') { throw 'Invalid distribution name.' }
    Grant-RuntimeLogon $Runtime 'SeBatchLogonRight'
    $scheduler = New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    $folder = $scheduler.GetFolder('\')
    $name = 'RokoRAG WSL Runtime - ' + $Runtime.Sid
    $description = 'RokoRAG installer: account-isolated WSL administration and startup'
    $existing = @(Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue)
    if ($existing.Count -and $existing[0].Description -ne $description) { throw "Task $name is not owned by RokoRAG." }
    if ($existing.Count -and @($existing[0].Actions | Where-Object {
        $_.Arguments -notmatch (' -Distribution ' + [regex]::Escape($Distribution) + '$')
    }).Count) { throw 'The runtime account task starts another distribution. Keep the existing distribution or plan an explicit Docker target migration.' }
    if ($existing.Count -and $existing[0].State -eq 'Running') {
        Stop-ScheduledTask -TaskName $name
        # Stop only our Windows helper, never terminate shared WSL distributions.
        Start-Sleep -Seconds 2
    }
    $task = $scheduler.NewTask(0)
    $task.RegistrationInfo.Description = $description
    $task.Principal.UserId = $Runtime.Name
    $task.Principal.LogonType = 1 # TASK_LOGON_PASSWORD
    $task.Principal.RunLevel = 0 # No elevated runtime token.
    $task.Settings.Enabled = $true
    $task.Settings.StartWhenAvailable = $true
    $task.Settings.DisallowStartIfOnBatteries = $false
    $task.Settings.StopIfGoingOnBatteries = $false
    $task.Settings.ExecutionTimeLimit = 'PT0S'
    $task.Settings.MultipleInstances = 2 # IgnoreNew
    $task.Settings.RestartCount = 3
    $task.Settings.RestartInterval = 'PT1M'
    $null = $task.Triggers.Create(8) # Boot trigger, no interactive sign-in required.
    $action = $task.Actions.Create(0)
    $action.Path = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $script = Join-Path $BundleRoot 'scripts\setup\runtime-wsl.ps1'
    $action.Arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -File "' + $script + '" -Mode server -RuntimeSid ' + $Runtime.Sid + ' -Distribution ' + $Distribution
    $action.WorkingDirectory = $BundleRoot
    # COM requires a transient plaintext string. It is never serialized or passed
    # to a process. Windows Task Scheduler stores the logon credential.
    $password = $Runtime.Credential.GetNetworkCredential().Password
    try { $registered = $folder.RegisterTaskDefinition($name,$task,6,$Runtime.Name,$password,1,$null) }
    finally { $password = $null }
    $null = $registered.Run($null)
    Remove-LegacyRuntimeTask ('RokoRAG WSL - ' + $Runtime.Sid + ' - ' + $Distribution) @('RokoRAG installer: start selected WSL distribution at account sign-in')
    $script:WslRuntimeSid = $Runtime.Sid
    Write-Host "WSL runtime task registered for $($Runtime.Name), including startup before sign-in."
    # A fresh profile/first task startup can take time. Only retry read-only inventory.
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    do {
        try { $null = Invoke-RuntimeWsl @('--list','--quiet'); return }
        catch {
            # A WSL exit code means the task already accepted and ran our command.
            # Retrying a command failure cannot make the Windows task ready.
            if ($_.Exception.Data.Contains('ExitCode') -or [DateTime]::UtcNow -ge $deadline) { throw }
            Write-Host 'Waiting for the runtime account task...'
            Start-Sleep -Seconds 2
        }
    } while ($true)
}

function Remove-LegacyRuntimeTask([string]$Name, [string[]]$Descriptions) {
    $old = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($old -and $old.Description -in $Descriptions) {
        # Never stop or delete foreign tasks. Superseded installer task only.
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    }
}

function Invoke-RuntimeWsl([string[]]$Arguments, [int]$Timeout = 1800000) {
    $request = @{ arguments=$Arguments; input=''; timeout=$Timeout } | ConvertTo-Json -Depth 5 -Compress
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $info.Arguments = '-NoProfile -NonInteractive -File "' + (Join-Path $PSScriptRoot 'runtime-wsl.ps1') + '" -RuntimeSid ' + $script:WslRuntimeSid
    $info.UseShellExecute=$false; $info.CreateNoWindow=$true
    $info.RedirectStandardInput=$true; $info.RedirectStandardOutput=$true; $info.RedirectStandardError=$true
    $process = [Diagnostics.Process]::Start($info)
    try {
        $output = $process.StandardOutput.ReadToEndAsync()
        $errors = $process.StandardError.ReadToEndAsync()
        $process.StandardInput.WriteLine($request)
        $process.StandardInput.Close()
        $timer = [Diagnostics.Stopwatch]::StartNew()
        while (-not $process.WaitForExit(10000)) {
            Write-Host ("WSL command under the runtime account is still running ({0:N0}s)..." -f $timer.Elapsed.TotalSeconds)
            if ($timer.ElapsedMilliseconds -gt ($Timeout + 45000)) {
                $process.Kill()
                throw 'Runtime command timed out. Inspect the selected account task and WSL state before retrying.'
            }
        }
        if ($process.ExitCode -ne 0) { throw 'The runtime task is unavailable. Check its logon credentials and batch-logon policy.' }
        $result = $output.GetAwaiter().GetResult() | ConvertFrom-Json
        $null = $errors.GetAwaiter().GetResult()
    } finally { $process.Dispose() }
    foreach ($field in @('stderr','stdout')) {
        $bytes = [Convert]::FromBase64String($result.$field)
        $text = if ($bytes -contains 0) { [Text.Encoding]::Unicode.GetString($bytes) } else { [Text.Encoding]::UTF8.GetString($bytes) }
        if ($field -eq 'stderr' -and $text) { Write-Host $text }
        elseif ($text) { Write-Output $text }
    }
    if ($result.code -ne 0) {
        $failure = [Exception]::new("WSL command under the runtime account failed (exit $($result.code)).")
        $failure.Data['ExitCode'] = $result.code
        throw $failure
    }
}

function Get-RuntimeNativeVersions([string]$Executable, [string]$BundleRoot) {
    $running = $null
    $required = $null
    try {
        if ($Executable) {
            $directory = Split-Path -Parent $Executable
            $running = [Diagnostics.FileVersionInfo]::GetVersionInfo((Join-Path $directory 'RokoRAG.Agent.Management.dll')).ProductVersion
        }
    } catch { }
    try {
        $manifest = Get-Content -LiteralPath (Join-Path $BundleRoot 'release-manifest.json') -Raw -ErrorAction Stop | ConvertFrom-Json
        $required = $manifest.compatibility.nativeRelease
    } catch { }
    return @{ Running=$running; Required=$required }
}

function Test-RuntimeNativeRelease([string]$Executable, [string]$BundleRoot) {
    try {
        if (-not $Executable) { return $false }
        $manifest = Get-Content -LiteralPath (Join-Path $BundleRoot 'release-manifest.json') -Raw | ConvertFrom-Json
        $directory = Split-Path -Parent $Executable
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo((Join-Path $directory 'RokoRAG.Agent.Management.dll')).ProductVersion
        if (-not $manifest.compatibility.nativeRelease -or ($version -split '\+', 2)[0] -ne $manifest.compatibility.nativeRelease) { return $false }
        $prefix = ([string]$manifest.native.executable) -replace '[^/]+$', ''
        $files = @($manifest.files.PSObject.Properties | Where-Object { $_.Name.StartsWith($prefix) })
        if (-not $files.Count) { return $false }
        foreach ($file in $files) {
            $path = [IO.Path]::GetFullPath((Join-Path $directory $file.Name.Substring($prefix.Length)))
            if (-not $path.StartsWith($directory.TrimEnd('\') + '\',[StringComparison]::OrdinalIgnoreCase) -or
                (Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop).Hash -ne $file.Value) { return $false }
        }
        return $true
    } catch { return $false }
}

function Wait-RuntimeNativeTransition($Runtime, [string]$NativeApp, [string]$BundleRoot, [switch]$NonInteractive) {
    while ($true) {
        $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
        $processes = @(Get-CimInstance Win32_Process -Filter "Name='RokoRAG.Agent.Host.exe'" | Where-Object { $_ })
        if (-not $processes.Count) { return }
        $ready = $processes.Count -eq 1
        foreach ($process in $processes) {
            $matches = Test-RuntimeNativeRelease $process.ExecutablePath $BundleRoot
            $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
            $sameAccount = $owner.ReturnValue -eq 0 -and $owner.Sid -eq $Runtime.Sid
            $managed = $service -and $service.ProcessId -eq $process.ProcessId
            if ($matches -and $sameAccount -and $managed -and $process.ExecutablePath -ieq $NativeApp) {
                Write-Host 'The running Native service matches this release and runtime account.'
                continue
            }
            $ready = $false
            Write-Host "Native is already running (PID $($process.ProcessId)): $($process.ExecutablePath)"
            if (-not $matches) {
                $versions = Get-RuntimeNativeVersions $process.ExecutablePath $BundleRoot
                $runningVersion = if ($versions.Running) { $versions.Running } else { 'unknown (could not be read)' }
                $requiredVersion = if ($versions.Required) { $versions.Required } else { 'unknown (could not be read)' }
                Write-Host "Running Native version: $runningVersion"
                Write-Host "Bundle requires Native version: $requiredVersion"
                if ($versions.Running -and $versions.Required -and $versions.Running -eq $versions.Required) {
                    Write-Host 'The version numbers match, but the Native files differ from the bundle or could not be verified.' -ForegroundColor Yellow
                } else {
                    Write-Host 'The Native versions differ or could not be verified.' -ForegroundColor Yellow
                }
            }
            elseif (-not $sameAccount) { Write-Host 'Its release matches, but it is running under another Windows account.' -ForegroundColor Yellow }
            elseif (-not $managed) { Write-Host 'Its release matches. It needs to be stopped so setup can start it as the automatic Windows service.' }
            else { Write-Host 'Its release matches, but the service must restart from the installed release location.' }
        }
        if ($ready) { return }
        if ($NonInteractive) { throw 'Another Native process is running. Close it in Windows before retrying setup.' }
        Write-Host 'Shut down the Native Agent shown above. If it is a service, stop it in Services.'
        try { $answer = Read-Host 'Press Enter after stopping it to check again, or enter q to cancel setup' }
        catch { $answer = 'q' }
        if ($answer -ieq 'q') {
            $failure = [Exception]::new('Setup cancelled. The running Native Agent was not stopped by setup.')
            $failure.Data['SetupInputError'] = $true
            throw $failure
        }
    }
}

function Initialize-RuntimeNativeIdentity($Runtime, [string]$NativeApp, [string]$DataDirectory) {
    $trustState = Join-Path $DataDirectory 'identity/native-trust-v2.json'
    if (Test-Path -LiteralPath $trustState) {
        Write-Host 'Verifying existing Native identity and key access for the runtime account; pairing is preserved...'
    } else {
        Write-Host 'Preparing Native identity for first service start...'
        Write-Host 'Setup initializes the machine keys before starting Native. No separate manual launch is required.'
        Write-Host 'If an earlier initialization was interrupted, Native will check its recovery state before proceeding.'
    }
    & $NativeApp --initialize-identity --runtime-sid $Runtime.Sid --Agent:DataDirectory $DataDirectory | Out-Host
    if ($LASTEXITCODE -eq 21) {
        Write-Warning 'Windows audit recording could not be confirmed. Native was installed, but identity provisioning and startup require audit access. Correct the Windows channel policy/permissions and rerun setup.'
        return $false
    }
    if ($LASTEXITCODE -ne 0) { throw 'Native machine identity provisioning failed; the service was not started.' }
    return $true
}

function Install-RuntimeNativeService($Runtime, [string]$NativeApp, [string]$BundleRoot, [switch]$LocalOnly) {
    $name = 'RokoRAGNativeAgent'
    $NativeApp = [IO.Path]::GetFullPath($NativeApp)
    $data = Join-Path $env:ProgramData 'RokoRAG\WinAgent'
    $identity = Join-Path $data 'identity'
    if (Test-Path -LiteralPath $identity) {
        $owner = (Get-Acl -LiteralPath $identity).GetOwner([Security.Principal.SecurityIdentifier]).Value
        $marker = Join-Path $identity 'provisioned-runtime-sid'
        $provisioned = $owner -eq 'S-1-5-32-544' -and (Test-Path -LiteralPath $marker) -and ((Get-Content -LiteralPath $marker -Raw) -eq $Runtime.Sid)
        if ($owner -ne $Runtime.Sid -and -not $provisioned) {
            throw 'Existing Native identity belongs to another Windows account. Its private keys cannot be transferred by changing file permissions. Select its original account or arrange a separate identity migration; existing identity has not been changed.'
        }
    }
    $service = Get-CimInstance Win32_Service -Filter "Name='$name'"
    if ($service) {
        if ($service.Description -ne 'RokoRAG native storage and credential service' -and $service.PathName -ine ('"' + $NativeApp + '"')) {
            throw 'The existing RokoRAGNativeAgent service is not managed by this installer and targets another executable.'
        }
        # SCM commonly returns .\user even when setup supplied MACHINE\user.
        # NTAccount.Translate does not expand that local-machine shorthand.
        $serviceAccountName = [string]$service.StartName
        if ($serviceAccountName.StartsWith('.\')) {
            $serviceAccountName = $env:COMPUTERNAME + $serviceAccountName.Substring(1)
        }
        try {
            $registeredAccount = ([Security.Principal.NTAccount]$serviceAccountName).Translate([Security.Principal.SecurityIdentifier]).Value
        } catch {
            $failure = [Exception]::new("Cannot resolve the Native service logon account '$($service.StartName)'. Check its Log On account in Services and account/domain availability, then rerun setup. Service credentials were not changed.")
            $failure.Data['SetupInputError'] = $true
            throw $failure
        }
        if ($registeredAccount -ne $Runtime.Sid) { throw 'Existing Native service uses another account. Account migration requires explicit identity migration.' }
    }
    # Service/account ownership is checked before stopping an existing installation.
    $replacePayload = -not (Test-RuntimeNativeRelease $NativeApp $BundleRoot)
    $moveService = $service -and $service.PathName -ine ('"' + $NativeApp + '"')
    if ($service -and ($replacePayload -or $moveService) -and $service.State -ne 'Stopped') {
        Write-Host 'Stopping Native Agent to update its installed binaries...'
        Stop-Service -Name $name -ErrorAction Stop
        (Get-Service $name).WaitForStatus('Stopped', [TimeSpan]::FromSeconds(60))
    }
    Wait-RuntimeNativeTransition $Runtime $NativeApp $BundleRoot -NonInteractive:$LocalOnly
    if ($replacePayload) {
        Install-NativePayload $BundleRoot (Split-Path -Parent $NativeApp)
    }
    Set-RuntimeDirectoryAccess (Split-Path -Parent $NativeApp) $Runtime.Sid
    if ((Install-NativeAudit (Split-Path -Parent $NativeApp) $Runtime.Sid) -eq $false) { return $false }
    # Reconcile the same installer-owned rules before starting the listener.
    if (-not $LocalOnly) { $null = Initialize-NativeFirewall $NativeApp 'two-machine' $BundleRoot '' }
    $service = Get-CimInstance Win32_Service -Filter "Name='$name'"
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    Set-RuntimeDirectoryAccess $data $Runtime.Sid 'Modify'
    Grant-RuntimeLogon $Runtime 'SeServiceLogonRight'
    $identityReady = $true
    if (-not $service -or $service.State -ne 'Running') {
        $identityReady = (Initialize-RuntimeNativeIdentity $Runtime $NativeApp $data) -ne $false
    }
    $binary = '"' + $NativeApp + '"'
    if (-not $service) {
        New-Service -Name $name -BinaryPathName $binary -DisplayName 'RokoRAG Native Agent' `
            -Description 'RokoRAG native storage and credential service' -StartupType Automatic -Credential $Runtime.Credential | Out-Null
    } else {
        $password = $Runtime.Credential.GetNetworkCredential().Password
        try {
            $change = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{
                PathName=$binary; StartName=$Runtime.Name; StartPassword=$password; StartMode='Automatic'
            }
            if ($change.ReturnValue -ne 0) { throw "Windows could not update the Native service logon (status $($change.ReturnValue))." }
        } finally { $password = $null }
    }
    if (-not $identityReady) { return $false }
    Start-Service -Name $name -ErrorAction Stop
    (Get-Service $name).WaitForStatus('Running',[TimeSpan]::FromSeconds(60))
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        $service = Get-CimInstance Win32_Service -Filter "Name='$name'"
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($service.ProcessId)"
        if ($process -and $process.ExecutablePath -ieq $NativeApp) {
            $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
            $listenersReady = $true
            foreach ($port in @(7443,7444,7446)) {
                $listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $service.ProcessId }
                if (-not $listener) { $listenersReady = $false }
            }
            if ($owner.ReturnValue -eq 0 -and $owner.Sid -eq $Runtime.Sid -and $listenersReady) {
                if (-not (Test-NativeAuditReady $NativeApp)) { return $false }
                Remove-LegacyRuntimeTask ('RokoRAG Native Agent - ' + $Runtime.Sid) @(
                    'RokoRAG installer: Native Agent startup at account sign-in',
                    'RokoRAG installer: same-account Native and local WSL Docker supervisor')
                Write-Host "Native Windows service is ready under $($Runtime.Name)."
                return
            }
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Native service did not pass process/account/endpoint verification. Inspect Windows Application event logs.'
}
