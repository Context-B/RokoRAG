# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Authenticate local Agent identity using the Windows pipe server's process identity."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import ssl
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class NativeIdentity:
    certificate_pem: str
    fingerprint: str


def local_management_port(endpoint: str) -> int:
    parsed = urlparse(endpoint)
    if (parsed.scheme != 'https' or parsed.hostname not in {'localhost', '127.0.0.1', '::1'}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {'', '/'}):
        raise ValueError('Native management URL must be a local HTTPS address, for example https://localhost:7443.')
    return parsed.port or 443


_DISCOVER = r'''
$ErrorActionPreference = 'Stop'
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Text;
using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public static class RokoRAGPipePeer {
    [DllImport("kernel32.dll", SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool GetNamedPipeServerProcessId(IntPtr pipe, out uint processId);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern uint GetFinalPathNameByHandle(SafeFileHandle file, StringBuilder path, uint size, uint flags);
    public static string CanonicalPath(string path) {
        using (var file = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
            var result = new StringBuilder(32768);
            uint length = GetFinalPathNameByHandle(file.SafeFileHandle, result, (uint)result.Capacity, 0);
            if (length == 0 || length >= result.Capacity) throw new Win32Exception();
            return result.ToString();
        }
    }
}
'@
$port = [int]$request.port
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalAddress -in @('127.0.0.1', '::1') } |
    Select-Object -ExpandProperty OwningProcess -Unique)
if ($listeners.Count -ne 1) { throw 'No unique local management listener.' }
$agentProcessId = [int]$listeners[0]
$heldProcess = [Diagnostics.Process]::GetProcessById($agentProcessId)
$null = $heldProcess.Handle
try {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$agentProcessId"
    $expectedExecutable = [RokoRAGPipePeer]::CanonicalPath([string]$request.executable)
    if (-not [string]::Equals([RokoRAGPipePeer]::CanonicalPath($process.ExecutablePath), $expectedExecutable, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The listener does not belong to the selected Native Agent executable.'
    }
    $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
    if ($owner.ReturnValue -ne 0) { throw 'Cannot verify process owner.' }
    $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $service = Get-CimInstance Win32_Service -Filter "Name='RokoRAGNativeAgent'"
    if ($request.runtime -eq 'windows-service') {
        if (-not $service -or $service.ProcessId -ne $agentProcessId) { throw 'The listener is not the registered Windows service.' }
    } elseif ($owner.Sid -ne $currentSid) { throw 'The development Agent belongs to another Windows account.' }

    # The selected Agent code/account is the local trust anchor. No certificate
    # file or identity fetched over an unauthenticated network connection is trusted.
    $pipeName = switch ($request.purpose) {
        'storage' { "RokoRAG.Agent.StorageAccess.$agentProcessId" }
        'registration' { "RokoRAG.Agent.Registration.$agentProcessId" }
        default { "RokoRAG.Agent.Identity.$agentProcessId" }
    }
    $direction = if ($request.purpose -eq 'registration') { [IO.Pipes.PipeDirection]::InOut } else { [IO.Pipes.PipeDirection]::In }
    $impersonation = if ($request.purpose -eq 'registration') { [Security.Principal.TokenImpersonationLevel]::Identification } else { [Security.Principal.TokenImpersonationLevel]::Anonymous }
    $pipe = [IO.Pipes.NamedPipeClientStream]::new('.', $pipeName,
        $direction, [IO.Pipes.PipeOptions]::Asynchronous, $impersonation)
    try {
        $pipe.Connect(5000)
        [uint32]$serverProcessId = 0
        if (-not [RokoRAGPipePeer]::GetNamedPipeServerProcessId($pipe.SafePipeHandle.DangerousGetHandle(), [ref]$serverProcessId) -or
            $serverProcessId -ne $agentProcessId -or $heldProcess.HasExited) { throw 'Local identity pipe belongs to another process.' }
        if ($request.purpose -eq 'registration') {
            $commandBytes = [Text.Encoding]::UTF8.GetBytes(($request.command | ConvertTo-Json -Depth 8 -Compress) + "`n")
            $write = $pipe.WriteAsync($commandBytes, 0, $commandBytes.Length)
            if (-not $write.Wait(5000)) { throw 'Registration request timed out.' }
            $pipe.Flush()
        }
        $buffer = New-Object byte[] 16385
        $count = 0
        do {
            $read = $pipe.ReadAsync($buffer, $count, $buffer.Length - $count)
            if (-not $read.Wait(5000)) { throw 'Local identity read timed out.' }
            $received = $read.Result
            if ($received -eq 0) { break }
            $count += $received
        } while ($count -lt $buffer.Length -and $buffer[$count - 1] -ne 10)
        if ($count -gt 16384 -or $heldProcess.HasExited) { throw 'Invalid local identity response.' }
        $identity = [Text.Encoding]::UTF8.GetString($buffer, 0, $count) | ConvertFrom-Json
        if ($request.purpose -ne 'registration' -and $identity.process_id -ne $serverProcessId) { throw 'Identity process mismatch.' }
        $identity | ConvertTo-Json -Depth 8 -Compress
    } finally { $pipe.Dispose() }
} finally { $heldProcess.Dispose() }
'''


def discover_identity(endpoint: str, executable: Path, runtime: str) -> NativeIdentity:
    port = local_management_port(endpoint)
    if os.name != 'nt':
        raise ValueError('Local Native Agent identity discovery requires Windows.')
    try:
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', _DISCOVER],
            input=json.dumps({'port': port, 'executable': str(executable.resolve()), 'runtime': runtime}),
            capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise ValueError('Local Native Agent identity discovery timed out. Check that the rebuilt Agent is running.') from None
    if result.returncode:
        raise ValueError('Cannot authenticate the local Native Agent identity. Check that the rebuilt Agent is running '
                         'at the selected executable path and under the expected Windows account.')
    try:
        metadata = json.loads(result.stdout)
        if (not isinstance(metadata, dict) or type(metadata.get('protocol_version')) is not int
                or metadata['protocol_version'] != 1 or type(metadata.get('management_port')) is not int
                or metadata['management_port'] != port or type(metadata.get('process_id')) is not int
                or metadata['process_id'] <= 0 or not isinstance(metadata.get('certificate_der'), str)):
            raise ValueError()
        der = base64.b64decode(metadata['certificate_der'], validate=True)
        if not 1 <= len(der) <= 8192:
            raise ValueError()
        pem = ssl.DER_cert_to_PEM_cert(der)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=pem)
    except (ValueError, TypeError, ssl.SSLError):
        raise ValueError('Native Agent returned invalid local certificate metadata.') from None
    return NativeIdentity(pem, hashlib.sha256(der).hexdigest())


def storage_access_token(endpoint: str, executable: Path, runtime: str) -> str:
    """Read storage authority from the verified process's ACL-protected local pipe."""
    port = local_management_port(endpoint)
    if os.name != 'nt':
        raise ValueError('Native storage authorization requires Windows.')
    try:
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', _DISCOVER],
            input=json.dumps({'port': port, 'executable': str(executable.resolve()),
                              'runtime': runtime, 'purpose': 'storage'}),
            capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise ValueError()
        value = json.loads(result.stdout)
        token = value.get('access_token')
        if (value.get('protocol_version') != 1 or type(value.get('process_id')) is not int
                or value['process_id'] <= 0 or not isinstance(token, str) or len(token) != 64
                or any(c not in '0123456789abcdefABCDEF' for c in token)):
            raise ValueError()
        return token
    except (ValueError, AttributeError, subprocess.TimeoutExpired):
        raise ValueError('Cannot authorize Native storage management. Run as the Agent account or an elevated local administrator, '
                         'and verify that the rebuilt Agent exposes its storage authorization pipe.') from None


def registration_operation(endpoint: str, executable: Path, runtime: str, command: dict) -> dict:
    """Invoke the runtime-account or administrator pipe after verifying its process identity."""
    if os.name != 'nt':
        raise ValueError('Native registration issuance requires Windows.')
    try:
        result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', _DISCOVER],
            input=json.dumps({'port': local_management_port(endpoint), 'executable': str(executable.resolve()),
                              'runtime': runtime, 'purpose': 'registration', 'command': command}),
            capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise ValueError('Cannot authenticate the Native registration pipe.')
        response = json.loads(result.stdout)
        if response.get('ok') is not True:
            if command.get('operation') == 'refresh-pairing':
                if response.get('error') == 'RECOVERY_CONTROLLER_REQUIRED':
                    raise ValueError('Multiple Native configuration owners exist; supply --native-controller-id UUID for the intended controller.')
                if response.get('error') == 'ADMINISTRATOR_REQUIRED':
                    raise ValueError('Pairing recovery requires an elevated Windows administrator terminal.')
            if response.get('error') == 'ADMINISTRATOR_REQUIRED':
                raise ValueError('Native registration issuance requires the Agent runtime account or an elevated local administrator.')
            raise ValueError('Native registration request was rejected; verify the endpoint and Agent state.')
        return response['result']
    except (KeyError, json.JSONDecodeError, subprocess.TimeoutExpired):
        raise ValueError('Native registration request failed or timed out; no package was confirmed.') from None
