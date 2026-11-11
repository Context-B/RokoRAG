[CmdletBinding()]
param([ValidateSet('server','client')][string]$Mode = 'client',
      [Parameter(Mandatory=$true)][string]$RuntimeSid,
      [string]$Distribution)
$ErrorActionPreference = 'Stop'
Add-Type -Path (Join-Path $PSScriptRoot 'runtime-pipe.cs')
if ($RuntimeSid -notmatch '^S-1-5-21-(\d+-){3}\d+$') { throw 'Expected an ordinary Windows runtime account SID.' }
$pipeName = 'RokoRAG.Wsl.' + $RuntimeSid
if ($Mode -eq 'server') {
    if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne $RuntimeSid) { throw 'Runtime task account mismatch.' }
    if ($Distribution -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') { throw 'Invalid distribution.' }
    # On-demand setup can connect even before the distribution has been provisioned.
    # On subsequent Windows boots systemd starts Docker as the distribution starts.
    try { $null = [RokoRuntimePipe]::Run(@('-d',$Distribution,'-u','root','--exec','systemctl','start','docker'),@(),60000) } catch { }
    while ($true) {
        $pipe = [RokoRuntimePipe]::Server($pipeName)
        try {
            $pipe.WaitForConnection()
            $request = [RokoRuntimePipe]::ReadLine($pipe,30000) | ConvertFrom-Json
            if (-not [RokoRuntimePipe]::IsAdmin($pipe)) { throw 'Elevated administrator required.' }
            $limit = [int]$request.timeout
            if ($limit -lt 1000 -or $limit -gt 3600000) { throw 'Invalid runtime command deadline.' }
            $result = [RokoRuntimePipe]::Run([string[]]$request.arguments,[Convert]::FromBase64String($request.input),$limit)
            [RokoRuntimePipe]::WriteLine($pipe,($result | ConvertTo-Json -Compress))
        } catch {
            # Never include command data (which can contain enrollment tokens) in diagnostics.
            try { [RokoRuntimePipe]::WriteLine($pipe,'{"code":1,"stdout":"","stderr":"","error":"Runtime command failed or timed out. Check the selected account, WSL distribution and task status."}') } catch { }
        } finally { $pipe.Dispose() }
    }
} else {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $pipe = [IO.Pipes.NamedPipeClientStream]::new('.', $pipeName, [IO.Pipes.PipeDirection]::InOut,
        [IO.Pipes.PipeOptions]::Asynchronous, [Security.Principal.TokenImpersonationLevel]::Identification)
    try {
        $pipe.Connect(10000)
        [uint32]$serverId=0
        if (-not [RokoRuntimePipe]::GetNamedPipeServerProcessId($pipe.SafePipeHandle.DangerousGetHandle(),[ref]$serverId)) { throw 'Cannot authenticate runtime task.' }
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$serverId"
        $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
        if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $RuntimeSid) { throw 'Runtime task owner mismatch.' }
        [RokoRuntimePipe]::WriteLine($pipe,($request | ConvertTo-Json -Depth 5 -Compress))
        [Console]::Out.Write([RokoRuntimePipe]::ReadLine($pipe,([int]$request.timeout + 30000)))
    } finally { $pipe.Dispose() }
}
