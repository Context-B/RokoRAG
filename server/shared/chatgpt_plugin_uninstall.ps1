param([string]$InstallRoot = [Environment]::GetFolderPath('UserProfile'))
$ErrorActionPreference = 'Stop'
$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'RokoRAG-ChatGPT-Local\plugin.json') -Raw | ConvertFrom-Json
$name = [string]$manifest.name
if ($name -notmatch '^rokorag-local-[0-9a-f]{32}$') { throw 'Invalid RokoRAG plugin name.' }
$homeDir = [System.IO.Path]::GetFullPath($InstallRoot)
$target = Join-Path $homeDir ".codex\plugins\$name"
$root = [System.IO.Path]::GetFullPath((Join-Path $homeDir '.codex\plugins'))
$resolvedTarget = [System.IO.Path]::GetFullPath($target)
if (-not $resolvedTarget.StartsWith($root + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'Plugin path is outside the expected installation directory.'
}
$marketplace = Join-Path $homeDir '.agents\plugins\marketplace.json'
if (Test-Path -LiteralPath $marketplace) {
    $catalog = Get-Content -LiteralPath $marketplace -Raw | ConvertFrom-Json
    Copy-Item -LiteralPath $marketplace -Destination "$marketplace.bak" -Force
    $catalog.plugins = @($catalog.plugins | Where-Object { $_.name -ne $name })
    $temp = "$marketplace.tmp"
    [System.IO.File]::WriteAllText($temp, ($catalog | ConvertTo-Json -Depth 32), [System.Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath $temp -Destination $marketplace -Force
}
if (Test-Path -LiteralPath $target) {
    if ((Get-Item -LiteralPath $target).Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'Plugin directory is a link; remove it manually.' }
    Remove-Item -LiteralPath $target -Recurse -Force
}
Write-Host "Removed $name for this Windows user. Restart ChatGPT Desktop."
