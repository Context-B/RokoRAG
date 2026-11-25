# Shared functions allow testing menu dispatch without running external suites.
function Select-TestCategory {
    $choices = @('All','Python','Postgres','Native','Desktop','Launcher','Backups')
    Write-Host "`nRokoRAG pre-push checks"
    Write-Host '1. All - recommended before pushing'
    Write-Host '2. Python server tests, coverage and documentation links'
    Write-Host '3. PostgreSQL integration tests'
    Write-Host '4. Native Windows tests'
    Write-Host '5. Desktop connector tests and packaging'
    Write-Host '6. Linux launcher tests'
    Write-Host '7. Backup contracts and isolated PostgreSQL recovery'
    Write-Host '0. Exit'
    while ($true) {
        $answer = Read-Host 'Choose a category'
        if ($answer -eq '0') { return '' }
        if ($answer -match '^[1-7]$') { return $choices[[int]$answer - 1] }
        Write-Host 'Enter a number from 0 to 7.'
    }
}

function Invoke-TestCommand {
    param([string]$Executable, [string[]]$Arguments, [string]$Directory, [string]$Log)
    Push-Location -LiteralPath $Directory
    try {
        # PowerShell 5.1 treats redirected native stderr as ErrorRecord objects.
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments 2>&1 | ForEach-Object { [string]$_ } | Tee-Object -FilePath $Log -Append | Out-Host
        $code = $LASTEXITCODE
        if ($code -ne 0) {
            $failure = New-Object System.Exception("$Executable failed with exit code $code. See $Log")
            $failure.Data['ExitCode'] = $code
            throw $failure
        }
    } finally { Pop-Location }
}

function Invoke-TestCategory {
    param([string]$Name, [string]$Root, [string]$Reports)
    $server = Join-Path $Root 'server'
    $log = Join-Path $Reports ($Name + '.log')
    $required = switch ($Name) {
        'Python' { @('uv') }; 'Postgres' { @('uv','docker') }; 'Native' { @('dotnet') }
        'Desktop' { @('uv','go') }; 'Launcher' { @('uv','go','docker') }
        'Backups' { @('uv','docker') }
    }
    foreach ($tool in $required) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "Missing prerequisite: $tool ($Name)." }
    }
    if ($required -contains 'docker') { Invoke-TestCommand 'docker' @('version','--format','{{.Server.Version}}') $server $log }
    if ($required -contains 'uv') {
        Invoke-TestCommand 'uv' @('sync','--frozen','--inexact','--extra','test','--extra','mcp-service','--group','backup-host') $server $log
    }
    $uv = @('run','--no-sync','python')
    switch ($Name) {
        'Python' {
            Invoke-TestCommand 'uv' ($uv + @('-m','compileall','-q','app','mcp_service','console','fastembed_service','shared','tests','test_app','scripts/test_postgres.py','scripts/test_launcher.py')) $server $log
            # Documentation moves and renames must not leave broken relative links.
            Invoke-TestCommand 'uv' ($uv + @('build/scripts/docs_bundle.py','--check')) $server $log
            $env:COVERAGE_FILE = Join-Path $Reports '.coverage'
            Invoke-TestCommand 'uv' ($uv + @('-m','coverage','run','-m','pytest','tests','test_app','-q','-ra','--maxfail=0',('--junitxml=' + (Join-Path $Reports 'python.xml')))) $server $log
            Invoke-TestCommand 'uv' ($uv + @('-m','coverage','report')) $server $log
        }
        'Postgres' { Invoke-TestCommand 'uv' ($uv + @('scripts/test_postgres.py','--output',(Join-Path $Reports 'postgres'))) $server $log }
        'Backups' {
            Invoke-TestCommand 'uv' ($uv + @('-m','pytest','tests/test_backups.py','tests/test_backup_manager.py','tests/test_backup_mount.py','tests/test_backup_package.py','tests/test_backup_recovery.py','tests/test_backup_verify.py','tests/test_backup_navigation.py','-q')) $server $log
            Invoke-TestCommand 'uv' ($uv + @('scripts/test_backups.py','--output',(Join-Path $Reports 'backups'))) $server $log
        }
        'Native' {
            $native = Join-Path $Root 'win-native'
            Invoke-TestCommand 'dotnet' @('--version') $native $log
            Invoke-TestCommand 'dotnet' @('test','RokoRAG.WinAgent.slnx','--configuration','Release','--logger','trx','--results-directory',(Join-Path $Reports 'native')) $native $log
        }
        'Desktop' {
            Invoke-TestCommand 'go' @('test','./...') (Join-Path $Root 'clients/claude-desktop') $log
            Invoke-TestCommand 'uv' ($uv + @('../clients/claude-desktop/test_mcp_package.py')) $server $log
        }
        'Launcher' { Invoke-TestCommand 'uv' ($uv + @('scripts/test_launcher.py')) $server $log }
    }
}

function Invoke-PrePush {
    param([string]$Root, [string]$Category)
    if (-not $Category) { $Category = Select-TestCategory }
    if (-not $Category) { return 0 }
    $categories = @('Python','Postgres','Native','Desktop','Launcher','Backups')
    if ($Category -ne 'All') { $categories = @($Category) }
    $reports = Join-Path $Root ('server/.local/pre-push/' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8))
    New-Item -ItemType Directory -Path $reports -Force | Out-Null
    $baseline = (& git -C $Root rev-parse HEAD 2>$null)
    $dirty = [bool](& git -C $Root status --porcelain 2>$null)
    Write-Host "Testing current working tree. Baseline: $baseline; dirty: $dirty"
    Write-Host "Reports: $reports"
    Write-Host 'Live identity, external-service and installation acceptance tests remain separate. Existing prerequisite skips are listed in test output.'
    $saved = @{}
    $names = @('COVERAGE_FILE','PGCONNECT_TIMEOUT','PYTEST_ADDOPTS','GOOS','GOARCH','ROKORAG_WINDOWS_AUTH_LAB') + @(Get-ChildItem Env: | Where-Object {
        $_.Name -match 'TEST_DATABASE_URL$|^RABBITMQ_TEST_URL$|^ROKORAG_(TEST_|RUN_|E2E_)'
    } | ForEach-Object { $_.Name })
    $results = @()
    try {
        foreach ($name in ($names | Select-Object -Unique)) {
            $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            [Environment]::SetEnvironmentVariable($name, $null, 'Process')
        }
        $env:PGCONNECT_TIMEOUT = '3'
        foreach ($name in $categories) {
            Write-Host "`n=== $name ==="
            $watch = [Diagnostics.Stopwatch]::StartNew()
            $status = 'Passed'; $code = 0; $message = ''
            try { Invoke-TestCategory $name $Root $reports }
            catch [System.Management.Automation.PipelineStoppedException] { throw }
            catch [System.OperationCanceledException] { throw }
            catch {
                $status = 'Failed'; $code = 1; $message = $_.Exception.Message
                if ($_.Exception.Data.Contains('ExitCode')) { $code = $_.Exception.Data['ExitCode'] }
                Add-Content -LiteralPath (Join-Path $reports ($name+'.log')) -Value $message
                Write-Host $message -ForegroundColor Red
            }
            $results += [pscustomobject]@{Category=$name;Status=$status;ExitCode=$code;Seconds=[math]::Round($watch.Elapsed.TotalSeconds,1);Message=$message;Log=(Join-Path $reports ($name+'.log'))}
        }
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
        $overall = if ($results.Count -eq $categories.Count -and -not @($results | Where-Object Status -ne 'Passed').Count) { 0 } else { 1 }
        [pscustomobject]@{Baseline=$baseline;Dirty=$dirty;Selection=$Category;ExitCode=$overall;Results=$results} | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $reports 'summary.json')
    }
    $results | Format-Table Category,Status,ExitCode,Seconds -AutoSize | Out-Host
    Write-Host "Reports: $reports"
    if ($results.Count -ne $categories.Count -or @($results | Where-Object Status -ne 'Passed').Count) {
        Write-Host 'Pre-push checks failed. Resolve failures before pushing.' -ForegroundColor Red
        return 1
    }
    if ($Category -eq 'All') { Write-Host 'All local pre-push checks passed. Rerun after changing code; hosted Linux CI remains a separate check.' }
    else { Write-Host 'Selected category passed. Run All before pushing.' }
    return 0
}
