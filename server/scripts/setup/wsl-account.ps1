# Functions only; importing this file never changes machine configuration.
function Show-RuntimePasswordNotice {
    Write-Host ''
    Write-Host 'Account password changes require maintenance.' -ForegroundColor Yellow
    Write-Host 'For an ordinary local or domain account, Windows does not automatically update passwords saved for services or password-based scheduled tasks.'
    Write-Host 'Setup registers password-based Windows service/task logons. Update their saved credentials whenever this runtime account password changes.'
    Write-Host 'Otherwise, RokoRAG may fail to start after a restart or reboot. This applies to personal accounts and ordinary dedicated service accounts.'
    Write-Host 'Rerun elevated setup with the same runtime account to update saved credentials. No password is written to RokoRAG configuration.'
    Write-Host ''
}

function Set-WslIdleTimeoutText([string]$Text) {
    # Preserve unrelated sections and comments; refuse ambiguous duplicate settings.
    $newline = if ($Text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $lines = [Collections.Generic.List[string]]::new()
    foreach ($line in ($Text -split '\r?\n')) { $lines.Add($line) }
    $general = -1; $end = $lines.Count; $key = -1; $inGeneral = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*\[([^\]]+)\]\s*(?:[#;].*)?$') {
            if ($inGeneral) { $end = $i }
            $inGeneral = $Matches[1] -ieq 'general'
            if ($inGeneral) {
                if ($general -ge 0) { throw 'Duplicate [general] sections in .wslconfig; resolve them before setup.' }
                $general = $i
            }
        } elseif ($inGeneral -and $lines[$i] -match '^\s*instanceIdleTimeout\s*=') {
            if ($key -ge 0) { throw 'Duplicate instanceIdleTimeout settings in .wslconfig; resolve them before setup.' }
            $key = $i
        }
    }
    if ($key -ge 0) {
        if ($lines[$key] -match '^\s*instanceIdleTimeout\s*=\s*-1\s*(?:[#;].*)?$') { return $Text }
        $lines[$key] = [regex]::Replace($lines[$key], '^(\s*instanceIdleTimeout\s*=)\s*[^#;]*', '${1}-1 ')
    } elseif ($general -ge 0) { $lines.Insert($end, 'instanceIdleTimeout=-1') }
    else {
        $lines.Add('[general]')
        $lines.Add('instanceIdleTimeout=-1')
        $lines.Add('')
    }
    return $lines -join $newline
}

function Confirm-WslIdleTimeout($RuntimeAccount) {
    $path = Join-Path $RuntimeAccount.Profile '.wslconfig'
    Write-Host "WSL runtime account: $($RuntimeAccount.Name)"
    Write-Host "Checking WSL configuration: $path"
    # Get-Item distinguishes missing files from access denied. Do not replace an unreadable file.
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue -ErrorVariable readErrors
    if ($readErrors -and $readErrors[0].CategoryInfo.Category -ne 'ObjectNotFound') { throw $readErrors[0] }
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "Refusing to modify linked WSL configuration: $path" }
    $original = if ($item) { [IO.File]::ReadAllText($path) } else { '' }
    $updated = Set-WslIdleTimeoutText $original
    if ($updated -ceq $original) { Write-Host 'WSL automatic distribution shutdown is disabled.'; return $false }
    Write-Host 'RokoRAG needs instanceIdleTimeout=-1 so Docker remains available without Native or a terminal open.'
    Write-Host 'This changes idle shutdown for all WSL distributions owned by this account. Other settings will be preserved.'
    if ((Read-Host "Update $path now? [y/N]") -notmatch '^(?i:y|yes)$') {
        throw 'WSL configuration was not changed. Set [general] instanceIdleTimeout=-1 for the runtime account before continuing.'
    }
    if ($item) { Copy-Item -LiteralPath $path -Destination ($path + '.rokorag-backup-' + [guid]::NewGuid().ToString('N')) -ErrorAction Stop }
    [IO.File]::WriteAllText((Join-Path $RuntimeAccount.Profile '.rokorag-wsl-restart-required'), 'WSL configuration changed by RokoRAG setup.')
    [IO.File]::WriteAllText($path, $updated, [Text.UTF8Encoding]::new($false))
    Write-Host 'WSL configuration updated. A WSL restart is required to apply it.'
    return $true
}

function Test-WslIdleReadiness([string]$Distribution) {
    Write-Host 'Checking that WSL stays running without a setup session (20 seconds)...'
    Start-Sleep -Seconds 20
    $running = ((Invoke-SetupCommand 'wsl.exe' @('--list','--running','--quiet') | Out-String).Replace([string][char]0, '') -split '\r?\n') | ForEach-Object { $_.Trim() }
    if ($Distribution -notin $running) {
        throw "WSL distribution $Distribution stopped after setup released its session. Verify that this WSL version supports [general] instanceIdleTimeout=-1 and restart WSL to apply the configuration. Docker was not deployed."
    }
    Write-Host 'WSL remains running after the idle check. No Native keep-alive was requested.'
}

function Restart-SetupWsl {
    Write-Host 'Applying WSL configuration requires shutting down WSL. This interrupts running distributions and their containers.'
    if ((Read-Host 'Shut down WSL now and continue setup? [y/N]') -notmatch '^(?i:y|yes)$') {
        throw 'Restart WSL during a maintenance window, then rerun setup. No distributions were stopped by setup.'
    }
    Invoke-SetupCommand 'wsl.exe' @('--shutdown')
}

