function Get-SetupFileName([string]$InstallerVersion, [switch]$Unsigned) {
    $suffix = if ($Unsigned) { '-unsigned-test' }
    "RokoRAG-Setup-$InstallerVersion$suffix.exe"
}

# Hold each destination for the entire build, including rollback on cancellation.
function Invoke-BuildOutput([hashtable]$Destinations, [scriptblock]$RunBuild, [switch]$Preview) {
    if ($Preview) { & $RunBuild; return }
    $locks = @()
    $patterns = @{
        native = '^rokorag-native-[a-z0-9_.-]+-win-x64(?:-signed)?\.zip(?:\.sha256|\.partial)?$'
        docker = '^rokorag-docker-[a-z0-9_.-]+-linux-amd64\.tar(?:\.sha256|\.partial)?$'
        wslc = '^(?:RokoRAG-Setup(?:-\d+\.\d+\.\d+)?(?:-unsigned-test)?\.exe|RokoRAG-Help-\d+\.\d+\.\d+\.zip|RokoRAG-images-\d+\.\d+\.\d+\.tar)$'
    }
    function Clear-BuildOutputs {
        foreach ($variant in $Destinations.Keys) {
            foreach ($file in [IO.Directory]::EnumerateFiles($Destinations[$variant])) {
                $name = [IO.Path]::GetFileName($file)
                if ($name -notmatch $patterns[$variant]) { continue }
                if ($variant -eq 'wslc' -and $name -like '*.exe') {
                    # Preserve the MSI version floor for installers predating version reservations.
                    $old = [version]::new()
                    if ([version]::TryParse([Diagnostics.FileVersionInfo]::GetVersionInfo($file).ProductVersion, [ref]$old)) {
                        $store = $env:ROKORAG_INSTALLER_VERSION_STORE
                        if (!$store) { $store = Join-Path $env:LOCALAPPDATA 'RokoRAG/installer-build-versions' }
                        $line = [IO.Directory]::CreateDirectory((Join-Path $store "$($old.Major).$($old.Minor)"))
                        [IO.File]::OpenWrite((Join-Path $line.FullName "$($old.Build).reserved")).Dispose()
                    }
                }
                Remove-Item -LiteralPath $file -Force -ErrorAction Stop
            }
        }
    }
    try {
        # Acquire every lock before retiring any outputs of a multi-target build.
        foreach ($variant in ($Destinations.Keys | Sort-Object)) {
            $dir = [IO.Directory]::CreateDirectory($Destinations[$variant])
            $locks += [IO.FileStream]::new((Join-Path $dir.FullName ".rokorag-$variant.lock"),
                [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write, [IO.FileShare]::None,
                1, [IO.FileOptions]::DeleteOnClose)
        }
        Clear-BuildOutputs
        $completedBuild = $false
        try {
            & $RunBuild
            $completedBuild = $true
        } finally {
            if (!$completedBuild) {
                try { Clear-BuildOutputs }
                catch { Write-Warning "Could not clean incomplete build outputs: $_" }
            }
        }
    } finally {
        foreach ($lock in $locks) { $lock.Dispose() }
    }
}
