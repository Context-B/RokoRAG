# Functions only. The packaged uninstall.ps1 invokes this from an elevated shell.
function Assert-UninstallAdministrator {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Open PowerShell as Administrator and rerun uninstall.ps1.'
    }
}

function Uninstall-NativeApplication {
    param([string]$ProgramRoot = (Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'RokoRAG'),
          [switch]$Confirmed)
    $ErrorActionPreference = 'Stop'
    Assert-UninstallAdministrator
    $ProgramRoot = [IO.Path]::GetFullPath($ProgramRoot).TrimEnd('\')
    $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
    if ($service -and $service.Description -ne 'RokoRAG native storage and credential service') {
        throw 'RokoRAGNativeAgent is not identified as an installer-managed service. Nothing was removed.'
    }
    $foreground = @(Get-CimInstance Win32_Process -Filter "Name='RokoRAG.Agent.Host.exe'" |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($ProgramRoot + '\', [StringComparison]::OrdinalIgnoreCase) -and
            (-not $service -or $_.ProcessId -ne $service.ProcessId) })
    if ($foreground.Count) {
        throw 'An installed Native executable is running outside the managed service. Close it and rerun uninstall; nothing was removed.'
    }
    $targets = @((Join-Path $ProgramRoot 'Native'))
    $releases = Join-Path $ProgramRoot 'releases'
    if (Test-Path -LiteralPath $releases) {
        foreach ($release in Get-ChildItem -LiteralPath $releases -Directory) {
            $manifestPath = Join-Path $release.FullName 'release-manifest.json'
            if (Test-Path -LiteralPath $manifestPath) {
                $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
                if ($manifest.native.executable -eq 'native/win-x64/RokoRAG.Agent.Host.exe') {
                    $targets += Join-Path $release.FullName 'native/win-x64'
                }
            }
        }
    }
    # Windows PowerShell can recurse through directory junctions. Refuse a
    # linked descendant before stopping the service or deleting any files.
    function Assert-UnlinkedTree([string]$Directory) {
        foreach ($child in Get-ChildItem -LiteralPath $Directory -Force) {
            if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Uninstall will not follow a linked Native file: $($child.FullName)"
            }
            if ($child.PSIsContainer) { Assert-UnlinkedTree $child.FullName }
        }
    }
    # Validate every absolute deletion target and ancestor before any mutation.
    foreach ($target in $targets) {
        $full = [IO.Path]::GetFullPath($target)
        if (-not $full.StartsWith($ProgramRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Uninstall target is outside the installation directory.'
        }
        $ancestor = $full
        while ($ancestor) {
            if ((Test-Path -LiteralPath $ancestor) -and
                ((Get-Item -LiteralPath $ancestor).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Uninstall will not follow directory links: $ancestor"
            }
            $ancestor = Split-Path -Parent $ancestor
        }
        if (Test-Path -LiteralPath $full) { Assert-UnlinkedTree $full }
    }
    $rules = @(Get-NetFirewallRule -Group 'RokoRAG installer - Native' -PolicyStore PersistentStore -ErrorAction SilentlyContinue)
    $task = Get-ScheduledTask -TaskName 'RokoRAG Native WSL Firewall' -ErrorAction SilentlyContinue
    if ($task -and $task.Description -ne 'RokoRAG installer: refresh WSL-only Native firewall rules') {
        throw 'The Native firewall task is not installer-owned. Nothing was removed.'
    }
    Write-Host 'Uninstall RokoRAG Native from this Windows machine?'
    Write-Host 'This stops and removes its Windows service, installed Native binaries, and installer-owned firewall rules.'
    Write-Host 'Native identity, private keys, pairing data, runtime account, and installer files are preserved for reinstall.'
    Write-Host 'The Linux Docker application and indexed data will not be deleted. Native access will stop.'
    if (!$Confirmed -and (Read-Host 'Uninstall Native now? [y/N]') -notmatch '^(?i:y|yes)$') {
        Write-Host 'Uninstall cancelled. Nothing was changed.'
        return
    }
    if ($service) {
        if ($service.State -ne 'Stopped') {
            Write-Host 'Stopping Native Agent...'
            Stop-Service -Name RokoRAGNativeAgent -ErrorAction Stop
            $controller = Get-Service -Name RokoRAGNativeAgent
            try { $controller.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(60)) }
            finally { $controller.Dispose() }
        }
        $result = Invoke-CimMethod -InputObject $service -MethodName Delete
        if ($result.ReturnValue -ne 0) { throw "Windows could not remove Native service (status $($result.ReturnValue))." }
    }
    if ($task) {
        Stop-ScheduledTask -InputObject $task -ErrorAction Stop
        Unregister-ScheduledTask -InputObject $task -Confirm:$false -ErrorAction Stop
    }
    foreach ($rule in $rules) {
        Remove-NetFirewallRule -Name $rule.Name -PolicyStore PersistentStore -ErrorAction Stop
    }
    foreach ($target in $targets) {
        if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    }
    Write-Host 'RokoRAG Native uninstalled successfully.' -ForegroundColor Green
    Write-Host 'Identity and pairing data were preserved. Reinstall using setup.ps1 with the same runtime account.'
}
