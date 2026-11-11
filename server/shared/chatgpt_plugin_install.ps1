param([string]$InstallRoot = [Environment]::GetFolderPath('UserProfile'))
$ErrorActionPreference = 'Stop'
$package = Join-Path $PSScriptRoot 'RokoRAG-ChatGPT-Local'
$manifest = Get-Content -LiteralPath (Join-Path $package 'plugin.json') -Raw | ConvertFrom-Json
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
New-Item -ItemType Directory -Force -Path (Split-Path $target), (Split-Path $marketplace) | Out-Null
if (Test-Path -LiteralPath $marketplace) {
    $catalog = Get-Content -LiteralPath $marketplace -Raw | ConvertFrom-Json
    Copy-Item -LiteralPath $marketplace -Destination "$marketplace.bak" -Force
} else {
    $catalog = [pscustomobject]@{ name = 'local-personal'; plugins = @() }
}
if (-not $catalog -or -not ($catalog.PSObject.Properties.Name -contains 'plugins')) { throw 'Personal marketplace has no plugins list.' }
if (Test-Path -LiteralPath $target) {
    if ((Get-Item -LiteralPath $target).Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'Plugin directory is a link; remove it manually.' }
}
New-Item -ItemType Directory -Force -Path $target | Out-Null
Get-ChildItem -LiteralPath $package | Copy-Item -Destination $target -Recurse -Force
$entry = [pscustomobject]@{
    name = $name
    source = [pscustomobject]@{ source = 'local'; path = "./.codex/plugins/$name" }
    policy = [pscustomobject]@{ installation = 'AVAILABLE'; authentication = 'ON_INSTALL' }
    category = 'Productivity'
}
$catalog.plugins = @($catalog.plugins | Where-Object { $_.name -ne $name }) + @($entry)
$temp = "$marketplace.tmp"
[System.IO.File]::WriteAllText($temp, ($catalog | ConvertTo-Json -Depth 32), [System.Text.UTF8Encoding]::new($false))
Move-Item -LiteralPath $temp -Destination $marketplace -Force
Write-Host "Installed $name for this Windows user. Restart ChatGPT Desktop, find the plugin, and enable it in a local Work thread."
