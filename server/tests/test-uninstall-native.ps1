# Simulate an installed Native Agent and verify uninstall confirmation and cleanup
# against recorded operations.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/setup/uninstall-native.ps1')
function Assert-UninstallAdministrator { }
$script:events = [Collections.Generic.List[string]]::new()
$script:answer = 'n'
$script:foreign = $false
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -eq 'Win32_Service') {
        return @{Description=$(if ($script:foreign) {'Other'} else {'RokoRAG native storage and credential service'}); State='Stopped'; ProcessId=0}
    }
}
function Test-Path { param($LiteralPath) return $LiteralPath -eq 'C:\RokoRAG-Uninstall-Test\Native' }
function Get-Item { return @{Attributes=[IO.FileAttributes]::Directory} }
function Get-ChildItem { param($LiteralPath,[switch]$Force) }
function Get-NetFirewallRule {
    param($Group,$PolicyStore,$ErrorAction)
    if ($Group -ne 'RokoRAG installer - Native') { throw 'Unsafe firewall selection' }
    return @{Name='RokoRAG-Native-7446'}
}
function Get-ScheduledTask { return $null }
function Read-Host { return $script:answer }
function Invoke-CimMethod { param($InputObject,$MethodName) $script:events.Add($MethodName); return @{ReturnValue=0} }
function Remove-NetFirewallRule { param($Name,$PolicyStore,$ErrorAction) $script:events.Add($Name) }
function Remove-Item {
    param($LiteralPath,[switch]$Recurse,[switch]$Force)
    if ($LiteralPath -ne 'C:\RokoRAG-Uninstall-Test\Native') { throw 'Unsafe deletion target' }
    $script:events.Add('binaries')
}
Uninstall-NativeApplication 'C:\RokoRAG-Uninstall-Test'
if ($script:events.Count) { throw 'Cancellation changed the installation' }
$script:answer='y'
Uninstall-NativeApplication 'C:\RokoRAG-Uninstall-Test'
if (($script:events -join ',') -ne 'Delete,RokoRAG-Native-7446,binaries') { throw 'Incorrect removal sequence' }
$script:foreign=$true
$failed=$false
try { Uninstall-NativeApplication 'C:\RokoRAG-Uninstall-Test' } catch { $failed=$true }
if (-not $failed -or $script:events.Count -ne 3) { throw 'Foreign service must not be removed' }
Write-Host 'Uninstall tests passed; no Windows configuration changed.'
