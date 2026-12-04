# Exercise the compiled bootstrapper against every WiX relation and resume type.
# Run without installing packages or asking Burn to change a live deployment.
param([Parameter(Mandatory)][string]$Bootstrapper)
$ErrorActionPreference = 'Stop'
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path $Bootstrapper).Path)
$type = $assembly.GetType('RokoRAG.Bootstrap.Bootstrapper', $true)
$guard = $type.GetMethod('CanClean', [Reflection.BindingFlags]'Static,NonPublic')
$orphan = $type.GetMethod('CanOfferNativeRecovery', [Reflection.BindingFlags]'Static,NonPublic')
$freshInstall = $type.GetMethod('CanRecoverBeforeInstall', [Reflection.BindingFlags]'Static,NonPublic')
$relation, $resume, $action = $guard.GetParameters()[1..3].ParameterType
$count = 0
foreach ($kind in [Enum]::GetValues($relation)) {
    foreach ($continuation in [Enum]::GetValues($resume)) {
        foreach ($launch in [Enum]::GetValues($action)) {
            $fresh = $kind.ToString() -eq 'None' -and $continuation.ToString() -in 'Arp','None' -and $launch.ToString() -in 'Install','Modify'
            foreach ($registered in @($true,$false)) {
                $argsForRecovery = @($true,$registered,$kind,$continuation,$false,$launch)
                if ($orphan.Invoke($null,$argsForRecovery) -ne ($fresh -and !$registered)) { throw 'Unexpected Native recovery action.' }
                $argsForRecovery[4] = $true
                if ($orphan.Invoke($null,$argsForRecovery)) { throw 'Passthrough launched Native recovery.' }
                $inputs = @($false,$false,$registered,$kind,$continuation,$false,$launch,[Enum]::Parse($action,'Install'))
                if ($freshInstall.Invoke($null,$inputs) -ne ($fresh -and !$registered)) { throw 'Unexpected install cleanup.' }
                foreach ($index in 0,1,5) {
                    $inputs[$index] = $true
                    if ($freshInstall.Invoke($null,$inputs)) { throw 'Related, resumed, or passthrough install cleaned Native.' }
                    $inputs[$index] = $false
                }
                $inputs[7] = [Enum]::Parse($action,'Repair')
                if ($freshInstall.Invoke($null,$inputs)) { throw 'Repair cleaned Native.' }
            }
        }
        foreach ($case in @(
            @('Uninstall','Uninstall',$false,$true),
            @('Modify','Uninstall',$true,$true),
            @('Install','Uninstall',$true,$true),
            @('Install','Uninstall',$false,$false),
            @('Install','Install',$false,$false),
            @('Repair','Repair',$false,$false),
            @('Repair','Uninstall',$true,$false)
        )) {
            foreach ($registered in @($true,$false)) {
                $expected = $registered -and $kind.ToString() -eq 'None' -and $continuation.ToString() -in 'None','Arp' -and $case[3]
                $arguments = @($registered, $kind, $continuation, [Enum]::Parse($action,$case[0]), [Enum]::Parse($action,$case[1]), $case[2])
                if ($guard.Invoke($null, ($arguments + $false)) -ne $expected -or $guard.Invoke($null, ($arguments + $true))) {
                    throw "Incorrect uninstall authorization for $kind, $continuation, $case, registered=$registered."
                }
                $count += 2
            }
        }
    }
}
Write-Output "Verified $count Windows Installer uninstall-intent cases."

# Burn's package phase can succeed while the independent Native cleanup fails.
# The final dialog and process status must reflect the remaining component.
$outcome = $assembly.GetType('RokoRAG.Bootstrap.NativeCleanup', $true).GetMethod(
    'Outcome', [Reflection.BindingFlags]'Static,NonPublic')
foreach ($code in 22,23,24,26,27,28,29,30,31,32,33,34) {
    $actual = $outcome.Invoke($null,@($code))
    if ($actual.Item1 -eq 0 -or $actual.Item2 -notlike 'Uninstall incomplete*') {
        throw "Native cleanup $code reported a successful or ambiguous removal."
    }
}
if ($outcome.Invoke($null,@(3010)).Item1 -ne 3010) { throw 'Pending reboot reported as completed.' }
Write-Output 'Verified incomplete cleanup and pending-reboot reporting.'
