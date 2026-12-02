#requires -version 5.1
# Replace uv with a recorder to verify the registry command and its configuration path.
$ErrorActionPreference = 'Stop'
$global:registryWrapperCalls = @()
function uv {
    $global:registryWrapperCalls += ,@($args)
    $global:LASTEXITCODE = 0
}
& (Join-Path $PSScriptRoot '../build/start-registry.ps1') -config 'test-config.json'
$command = $global:registryWrapperCalls[-1]
if ($command -notcontains '--registry-only' -or $command -notcontains 'test-config.json') { throw 'Startup did not delegate to the builder.' }
Write-Host 'Registry startup wrapper check passed.'
