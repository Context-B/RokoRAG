# Exercise the deployer's profile conversions without changing an installation.
# Pass the rokorag-deploy.dll from a Windows build or staged installer.
#Requires -Version 7.4
param([Parameter(Mandatory)][string]$DeploymentAssembly)
$ErrorActionPreference = 'Stop'
$type = [Reflection.Assembly]::LoadFrom((Resolve-Path $DeploymentAssembly)).GetType('RokoRAG.Deploy.WindowsProfileMigrations', $true)
$apply = $type.GetMethods([Reflection.BindingFlags]'Static,NonPublic') |
    Where-Object { $_.Name -eq 'Apply' -and $_.GetParameters().Count -eq 2 }

# Simulate two successive changes in one target installer. The second step
# consumes a field introduced by the first, so skipping or reordering fails.
$steps = [Action[System.Text.Json.Nodes.JsonObject][]]@(
    { param($p) $p['capacity'] = $p['wsl_containers']['memory_mb'].DeepClone() }
    { param($p) $p['capacity_mib'] = $p['capacity'].DeepClone(); $null = $p.Remove('capacity') }
)
foreach ($settings in '{}','{"memory_mb":16384}') {
    $p = [System.Text.Json.Nodes.JsonNode]::Parse('{"version":2,"ingress":{"port":9443},"wsl_containers":' + $settings + '}')
    $null = $apply.Invoke($null, [object[]]@($p, $steps))
    $expected = if ($settings -eq '{}') { '8192' } else { '16384' }
    if ($p['version'].ToString() -ne '4' -or $p['capacity_mib'].GetValue[uint32]() -ne [uint32]$expected -or
        $p['ingress']['port'].ToString() -ne '9443' -or $p.ContainsKey('capacity')) {
        throw 'Direct migration across both formats did not preserve the original settings.'
    }
    $saved = $p.ToJsonString()
    $null = $apply.Invoke($null, [object[]]@($p, $steps))
    if ($p.ToJsonString() -ne $saved) { throw 'Retry reapplied a completed migration.' }
}
$future = [System.Text.Json.Nodes.JsonNode]::Parse('{"version":5}')
try { $null = $apply.Invoke($null, [object[]]@($future, $steps)); throw 'Unexpectedly accepted a newer profile.' }
catch { if ($_.Exception.GetBaseException() -isnot [IO.InvalidDataException]) { throw } }
Write-Output 'Skipped formats, preserved settings, retry, and newer-profile rejection passed.'
