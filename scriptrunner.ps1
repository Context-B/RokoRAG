#requires -version 5.1
[CmdletBinding()]
param([ValidateSet('All','Python','Postgres','Native','Desktop','Launcher','Backups')][string]$Category)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'server/scripts/pre-push.ps1')
try { exit (Invoke-PrePush -Root $PSScriptRoot -Category $Category) }
catch { Write-Error $_ -ErrorAction Continue; exit 1 }
