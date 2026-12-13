# Exercise installer sizing without allocating VMs or changing Windows settings.
#Requires -Version 7.4
param([Parameter(Mandatory)][string]$SetupAssembly)
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path $SetupAssembly))
$type = $assembly.GetType('RokoRAG.Setup.WindowsHost', $true)
$instance = [Reflection.BindingFlags]'NonPublic, Instance'
$static = [Reflection.BindingFlags]'NonPublic, Static'
$constructor = $type.GetConstructors($instance)[0]

# The observed processor count is the guest's count. Pressure is deliberately
# held at zero available bytes to prove it cannot change defaults or block a host.
foreach ($case in @(
    @(2, 12GB, 2, 6144, 1), @(16, 16GB, 8, 8192, 2),
    @(16, (48GB - 1), 8, 8192, 2), @(16, 48GB, 8, 16384, 2),
    @(16, 128GB, 8, 16384, 2)
)) {
    $hostData = $constructor.Invoke(@([int]$case[0], [uint64]$case[1], [uint64]0))
    $type.GetMethod('CheckCapacity', $instance).Invoke($hostData, @())
    $actual = foreach ($name in 'DefaultCpus','DefaultMemoryMiB','DefaultConcurrency') {
        $type.GetProperty($name, $instance).GetValue($hostData)
    }
    if (($actual -join ',') -ne ($case[2..4] -join ',') -or
        $type.GetProperty('MaximumMemoryMiB', $instance).GetValue($hostData) -lt $case[3]) {
        throw "Unexpected defaults or cap for $($case[0]) processors and $($case[1]) bytes: $actual"
    }
}
function Assert-Rejected([scriptblock]$Check, [string]$Expected) {
    try { & $Check } catch {
        if ($_.Exception.GetBaseException().Message -like $Expected) { return }
        throw
    }
    throw "Expected rejection matching $Expected"
}
foreach ($case in @(@(1, 12GB, '*2 processors*'), @(2, (12GB - 1), '*12 GiB*'))) {
    $hostData = $constructor.Invoke(@([int]$case[0], [uint64]$case[1], [uint64]0))
    Assert-Rejected { $type.GetMethod('CheckCapacity', $instance).Invoke($hostData, @()) } $case[2]
}
$platform = $type.GetMethod('CheckPlatform', $static)
foreach ($edition in 'Client','Server') { $platform.Invoke($null, @(26100, $edition, [uint16]0x8664, $true)) }
Assert-Rejected { $platform.Invoke($null, @(26100, 'Server Core', [uint16]0x8664, $true)) } '*Desktop Experience*'
Assert-Rejected { $platform.Invoke($null, @(22631, 'Client', [uint16]0x8664, $true)) } '*24H2*'
Assert-Rejected { $platform.Invoke($null, @(26100, 'Client', [uint16]0xaa64, $true)) } '*x64*'
Assert-Rejected { $platform.Invoke($null, @(26100, 'Client', [uint16]0x8664, $false)) } '*nested virtualization*'

# Staged program files count against the data drive only on a shared volume.
$drive = $assembly.GetType('RokoRAG.Setup.WindowsDisk').GetMethod('RequiredData', $static)
foreach ($case in @(@('c:\data', 15GB, 20GB, 35GB), @('D:\data', 15GB, 20GB, 30000000000))) {
    $bytes = $drive.Invoke($null, @('C:\staging', $case[0], [long]$case[1], [long]$case[2]))
    if ($bytes -ne $case[3]) { throw "Unexpected disk requirement for $($case[0]): $bytes" }
}
$require = $assembly.GetType('RokoRAG.Setup.WindowsDisk').GetMethod('Require', $static)
Assert-Rejected { $require.Invoke($null, @($env:SystemRoot, [long]::MaxValue)) } '*GB free and needs*'

# Review and retry load the saved choices. In particular, a legacy profile
# may intentionally leave the WSL CPU count unspecified.
$deploy = [Reflection.Assembly]::LoadFrom((Join-Path (Split-Path (Resolve-Path $SetupAssembly)) 'rokorag-deploy.dll'))
$profileType = $deploy.GetType('RokoRAG.Deploy.DeploymentProfile')
$resourcesType = $assembly.GetType('RokoRAG.Setup.SetupInstallation+Resources')
foreach ($savedCpu in @($null, [uint32]3)) {
    $doc = [System.Text.Json.Nodes.JsonNode]::Parse('{"wsl_containers":{},"settings":{"PARSING_CONCURRENCY":"3","EMBEDDING_CONCURRENCY":"1"}}')
    $profile = $profileType.GetConstructors()[0].Invoke(@('rokorag', $env:TEMP, [uint32]20480, $savedCpu, $doc))
    $resources = $resourcesType.GetMethod('FromProfile', $static).Invoke($null, @($profile))
    $resourcesType.GetMethod('Apply', $instance).Invoke($resources, [object[]]@($doc, $false))
    if ($doc['wsl_containers']['memory_mb'].GetValue[uint32]() -ne 20480 -or
        $doc['wsl_containers']['cpu_count']?.ToString() -ne ${savedCpu}?.ToString() -or
        $doc['settings']['PARSING_CONCURRENCY'].ToString() -ne '3') { throw 'Saved resource choices changed.' }
}
Write-Output 'Host prerequisites, sizing defaults, saved profiles and per-volume space checks passed.'
