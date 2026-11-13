# Registration is installation work; the Native runtime never changes Windows log policy.
function Install-NativeAudit([string]$NativeDirectory, [string]$RuntimeSid) {
    $channel = 'RokoRAG/Audit'
    $providerKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WINEVT\Publishers\{35de2713-945e-460f-a03a-3ef725af996f}'
    $channelKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WINEVT\Channels\RokoRAG/Audit'
    $temporary = $null
    try {
        # Never re-import over existing registration: preserve enablement, ACLs and policy.
        # The installed resource DLL path is stable across upgrades.
        if ((Test-Path -LiteralPath $channelKey -ErrorAction Stop) -or
            (Test-Path -LiteralPath $providerKey -ErrorAction Stop)) {
            Write-Host 'Preserving existing RokoRAG audit channel settings and permissions.'
        } else {
            $manifest = Join-Path $NativeDirectory 'RokoRAG.Audit.man'
            $resources = Join-Path $NativeDirectory 'RokoRAG.Agent.Audit.Resources.dll'
            if (-not (Test-Path -LiteralPath $manifest) -or -not (Test-Path -LiteralPath $resources)) {
                throw 'The Native payload is missing its audit manifest or message resources.'
            }
            # Keep the registered DLL outside the replaceable Native payload directory.
            $hash = (Get-FileHash -LiteralPath $resources -Algorithm SHA256).Hash
            $resourceDirectory = Join-Path (Split-Path $NativeDirectory -Parent) "AuditResources\$hash"
            New-Item -ItemType Directory -Path $resourceDirectory -Force | Out-Null
            $registeredResource = Join-Path $resourceDirectory 'RokoRAG.Agent.Audit.Resources.dll'
            if (-not (Test-Path -LiteralPath $registeredResource)) {
                Copy-Item -LiteralPath $resources -Destination $registeredResource -ErrorAction Stop
            }
            if ((Get-FileHash -LiteralPath $registeredResource -Algorithm SHA256).Hash -ne $hash) {
                throw 'Registered resource copy does not match the package.'
            }
            $resources = $registeredResource
            $sid = [Security.Principal.SecurityIdentifier]::new($RuntimeSid)
            [xml]$document = Get-Content -LiteralPath $manifest -Raw
            $node = $document.SelectSingleNode("//*[local-name()='channel']")
            # Read confirms writes. Runtime cannot clear the log.
            $node.SetAttribute('access', "O:BAG:SYD:(A;;0x7;;;SY)(A;;0x7;;;BA)(A;;0x1;;;S-1-5-32-573)(A;;0x3;;;$($sid.Value))")
            $temporary = Join-Path ([IO.Path]::GetTempPath()) ('rokorag-audit-' + [guid]::NewGuid().ToString('N') + '.man')
            $document.Save($temporary)
            & wevtutil.exe im $temporary "/rf:$resources" "/mf:$resources" 2>&1 | Out-Host
            if ($LASTEXITCODE -ne 0) { throw "Windows declined audit registration (exit $LASTEXITCODE)." }
            Write-Host 'Registered RokoRAG/Audit with initial 256 MiB circular retention defaults.'
        }
        $log = Get-WinEvent -ListLog $channel -ErrorAction Stop
        if (-not $log.IsEnabled) { throw 'The RokoRAG audit channel is disabled by its effective Windows configuration.' }
        return $true
    } catch {
        Write-Warning "Native audit setup needs administrator attention: $($_.Exception.Message) Installation may continue. Sensitive operations require a working audit channel; use Native --audit-status after startup. Existing Windows settings were not replaced."
        return $false
    } finally {
        if ($temporary -and (Test-Path -LiteralPath $temporary)) { Remove-Item -LiteralPath $temporary -Force }
    }
}
function Test-NativeAuditReady([string]$NativeApp) {
    try {
        $output = & $NativeApp --audit-status
        if ($LASTEXITCODE -ne 0) { throw 'Native audit status failed.' }
        $status = ($output -join "`n") | ConvertFrom-Json -ErrorAction Stop
        if ($status.available -ne $true -or $status.sensitive_operations_blocked -ne $false) {
            throw 'The service account could not confirm audit recording.'
        }
        return $true
    } catch {
        Write-Warning "Audit recording is not ready. Pairing skipped. $($_.Exception.Message)"
        return $false
    }
}
