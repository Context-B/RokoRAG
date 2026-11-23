#requires -version 5.1
# Replace uv with a recorder to verify how build and registry wrappers invoke their
# Python entry points.
$ErrorActionPreference = 'Stop'
$global:registryWrapperCalls = @()
function uv {
    $global:registryWrapperCalls += ,@($args)
    $global:LASTEXITCODE = 0
}
& (Join-Path $PSScriptRoot '../build/start-registry.ps1') -config 'test-config.json'
$command = $global:registryWrapperCalls[-1]
if ($command -notcontains '--registry-only' -or $command -notcontains 'test-config.json') { throw 'Startup did not delegate to the builder.' }
& (Join-Path $PSScriptRoot '../build/build.ps1') -version 'test-version'
$command = $global:registryWrapperCalls[-1]
if ($command -notcontains '--publish' -or $command -notcontains 'test-version') { throw 'Build did not select publish.' }
if ($command -notcontains '--working-tree') { throw 'Development build did not include working-tree changes.' }
& (Join-Path $PSScriptRoot '../build/build.ps1') -committed
if ($global:registryWrapperCalls[-1] -contains '--working-tree') { throw 'Committed build selected working-tree changes.' }
$build = Join-Path $PSScriptRoot '../build/build.ps1'
& $build -plan -nativeonly
$command = $global:registryWrapperCalls[-1]
if ($command -notcontains '--plan' -or $command -notcontains '--native-only' -or
    $command -contains '--publish') {
    throw 'Native-only preview options were not forwarded.'
}
try {
    & $build -sign-native
    throw 'Build accepted the removed signing option.'
} catch [System.Management.Automation.ParameterBindingException] {
    # Signing is a separate command, so the build must reject the old switch.
}
Write-Host 'Build and registry wrapper checks passed (mock uv).'
