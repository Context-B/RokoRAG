# Stage only verified Native binaries, then replace the stable service directory.
# The caller must stop the managed service and resolve foreground processes first.
function Install-NativePayload([string]$BundleRoot, [string]$Destination) {
    $Destination = [IO.Path]::GetFullPath($Destination)
    $parent = Split-Path -Parent $Destination
    $manifest = Get-Content -LiteralPath (Join-Path $BundleRoot 'release-manifest.json') -Raw | ConvertFrom-Json
    $prefix = ([string]$manifest.native.executable) -replace '[^/]+$', ''
    $files = @($manifest.files.PSObject.Properties | Where-Object { $_.Name.StartsWith($prefix) })
    if (-not $files.Count -or $manifest.native.executable -ne ($prefix + 'RokoRAG.Agent.Host.exe')) {
        throw 'The release has no valid Native payload.'
    }
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
    if ((Test-Path -LiteralPath $Destination) -and
        ((Get-Item -LiteralPath $Destination).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The Native installation directory must not be a link.'
    }
    $stage = Join-Path $parent ('Native-stage-' + [guid]::NewGuid().ToString('N'))
    $backup = Join-Path $parent ('Native-backup-' + [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path $stage | Out-Null
        foreach ($file in $files) {
            $target = [IO.Path]::GetFullPath((Join-Path $stage $file.Name.Substring($prefix.Length)))
            $source = [IO.Path]::GetFullPath((Join-Path $BundleRoot $file.Name))
            if (-not $target.StartsWith($stage + '\', [StringComparison]::OrdinalIgnoreCase) -or
                -not $source.StartsWith([IO.Path]::GetFullPath($BundleRoot).TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Invalid Native payload path.'
            }
            New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
            Copy-Item -LiteralPath $source -Destination $target
            $actual = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
            if ($actual -ne $file.Value) {
                throw "Native payload checksum mismatch: $($file.Name). Source: $source. Expected SHA-256 $($file.Value); copied SHA-256 $actual."
            }
        }
        if (Test-Path -LiteralPath $Destination) { Move-Item -LiteralPath $Destination -Destination $backup }
        try { Move-Item -LiteralPath $stage -Destination $Destination }
        catch {
            if (Test-Path -LiteralPath $backup) { Move-Item -LiteralPath $backup -Destination $Destination }
            throw
        }
    } finally {
        foreach ($temporary in @($stage,$backup)) {
            # Only delete the exact generated temporary directories under this parent.
            if ([IO.Path]::GetFullPath((Split-Path -Parent $temporary)) -ne [IO.Path]::GetFullPath($parent)) {
                throw 'Invalid Native temporary directory.'
            }
            if ((Test-Path -LiteralPath $temporary) -and
                ($temporary -eq $stage -or (Test-Path -LiteralPath $Destination))) {
                Remove-Item -LiteralPath $temporary -Recurse -Force
            }
        }
    }
}
