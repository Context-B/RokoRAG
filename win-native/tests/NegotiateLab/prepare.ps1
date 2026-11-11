# Build the standalone Windows identity lab and create disposable ACL fixtures.
# Certificates are supplied separately; this script does not change machine trust.
param([string]$FixtureSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
$ErrorActionPreference = 'Stop'
$output = Join-Path $PSScriptRoot 'artifacts'
New-Item -ItemType Directory -Force $output | Out-Null
dotnet publish (Join-Path $PSScriptRoot 'NegotiateLab.csproj') -c Release -r win-x64 --self-contained true -o (Join-Path $output 'receiver')
if ($LASTEXITCODE) { throw 'Receiver publish failed' }
Push-Location (Join-Path $PSScriptRoot '../../../clients/claude-desktop')
try {
    go build -o (Join-Path $output 'negotiate-probe.exe') ./cmd/negotiate-probe
    if ($LASTEXITCODE) { throw 'Probe build failed' }
} finally { Pop-Location }
$fixtures = Join-Path $output 'fixtures'
New-Item -ItemType Directory -Force $fixtures | Out-Null
$sid = [System.Security.Principal.SecurityIdentifier]::new($FixtureSid)
foreach ($name in @('allow.txt', 'deny.txt')) {
    $path = Join-Path $fixtures $name
    # Do not overwrite an existing denied fixture; reset only its explicit lab rule.
    if (!(Test-Path $path)) { Set-Content -LiteralPath $path -Value 'RokoRAG disposable authorization fixture' }
    $acl = Get-Acl -LiteralPath $path
    foreach ($rule in @($acl.Access)) {
        if (!$rule.IsInherited -and $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -eq $FixtureSid) {
            $acl.RemoveAccessRuleSpecific($rule)
        }
    }
    $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($sid, 'ReadAndExecute', 'Allow'))
    if ($name -eq 'deny.txt') {
        $acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($sid, 'ReadData', 'Deny'))
    }
    Set-Acl -LiteralPath $path -AclObject $acl
}
Write-Host "Built lab in $output; expected receiver SID: $FixtureSid"
