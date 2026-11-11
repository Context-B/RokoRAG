#requires -version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$bundleroot,
      [Parameter(Mandatory=$true)][string]$nativeapp)
$ErrorActionPreference = 'Stop'
function Get-NativeProductVersion([string]$path) {
    return [Diagnostics.FileVersionInfo]::GetVersionInfo($path).ProductVersion
}
function Start-BundledNative([string]$bundleroot, [string]$nativeapp) {
    $manifest = Get-Content -LiteralPath (Join-Path $bundleroot 'release-manifest.json') -Raw | ConvertFrom-Json
    if (-not $manifest.compatibility.nativeRelease) { throw 'This bundle lacks Native compatibility metadata. Build a new installation bundle.' }
    $nativeapp = [IO.Path]::GetFullPath($nativeapp)
    function Assert-NativeFiles([string]$executable) {
        $directory = Split-Path -Parent $executable
        $version = Get-NativeProductVersion (Join-Path $directory 'RokoRAG.Agent.Management.dll')
        if (($version -split '\+', 2)[0] -ne $manifest.compatibility.nativeRelease) { throw "Native version $version is incompatible with this bundle (requires $($manifest.compatibility.nativeRelease))." }
        foreach ($entry in $manifest.files.PSObject.Properties) {
            if (-not $entry.Name.StartsWith('native/win-x64/')) { continue }
            $relative = $entry.Name.Substring('native/win-x64/'.Length)
            $path = [IO.Path]::GetFullPath((Join-Path $directory $relative))
            if (-not $path.StartsWith($directory.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -or
                -not (Test-Path -LiteralPath $path -PathType Leaf) -or
                (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.Value) {
                throw "Native at $directory does not match release $($manifest.compatibility.nativeRelease). Stop the old Agent and start Native from the matching bundle; no running process was replaced."
            }
        }
    }
    Assert-NativeFiles $nativeapp
    $processes = @(Get-CimInstance Win32_Process -Filter "Name='RokoRAG.Agent.Host.exe'")
    $process = $null
    if ($processes.Count -gt 1) { throw 'Multiple Native processes are running. Select and stop conflicting instances before setup.' }
    if ($processes.Count -eq 1) {
        $existing = $processes[0]
        if (-not $existing.ExecutablePath) { throw 'Cannot verify the running Native executable path. Run setup under the expected account as administrator.' }
        Assert-NativeFiles $existing.ExecutablePath
        $owner = Invoke-CimMethod -InputObject $existing -MethodName GetOwnerSid
        if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
            throw 'Native is running under another account. Use its configured account; setup will not replace it.'
        }
        if ([IO.Path]::GetFullPath($existing.ExecutablePath) -eq $nativeapp) {
            $process = Get-Process -Id $existing.ProcessId
        } else {
            # Both artifacts and the process owner were verified above. Relocate
            # the same release so the installed app never depends on extraction media.
            Write-Verbose 'Restarting the matching Native release from its installed location...'
            Stop-Process -Id $existing.ProcessId -ErrorAction Stop
            Wait-Process -Id $existing.ProcessId -Timeout 30 -ErrorAction SilentlyContinue
        }
    }
    $logDirectory = if (Test-Path -LiteralPath (Join-Path $bundleroot '.release-bundle')) {
        Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'RokoRAG\installations\rokorag\logs\native'
    } else { Join-Path $bundleroot '.local/native' }
    if (-not $process) {
        if (Get-NetTCPConnection -State Listen -LocalPort 7443 -ErrorAction SilentlyContinue) {
            throw 'Native management port 7443 is occupied by another process. Resolve the conflict before setup.'
        }
        New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
        $logId = [guid]::NewGuid().ToString('N')
        $process = Start-Process -FilePath $nativeapp -WorkingDirectory (Split-Path -Parent $nativeapp) -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput (Join-Path $logDirectory "$logId.stdout.log") `
            -RedirectStandardError (Join-Path $logDirectory "$logId.stderr.log")
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        if ($process.HasExited) { throw "Native exited during startup. Check $logDirectory." }
        $listener = Get-NetTCPConnection -State Listen -LocalPort 7443 -ErrorAction SilentlyContinue |
            Where-Object { $_.OwningProcess -eq $process.Id -and $_.LocalAddress -in @('127.0.0.1','::1') }
        if ($listener) { return $nativeapp }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Native did not open its local management endpoint within 60 seconds. Check its logs; setup has not started pairing.'
}
try { Start-BundledNative $bundleroot $nativeapp } catch {
    Write-Error $_ -ErrorAction Continue
    exit 1
}
