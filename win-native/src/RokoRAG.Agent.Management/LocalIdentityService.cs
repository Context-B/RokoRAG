// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace RokoRAG.Agent.Management;

/// <summary>Read-only local certificate bootstrap; no enrollment authority or secrets.</summary>
[SupportedOSPlatform("windows")]
public sealed class LocalIdentityService(
    X509Certificate2 certificate,
    int managementPort,
    ILogger<LocalIdentityService> logger,
    Func<X509Certificate2>? currentCertificate = null) : BackgroundService
{
    public static string PipeName(int processId) => $"RokoRAG.Agent.Identity.{processId}";

    public static PipeSecurity CreateSecurity()
    {
        PipeSecurity security = new();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
            PipeAccessRights.FullControl, AccessControlType.Deny));
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        security.AddAccessRule(new PipeAccessRule(identity.User!, PipeAccessRights.FullControl, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(
            new SecurityIdentifier(WellKnownSidType.AuthenticatedUserSid, null),
            PipeAccessRights.Read, AccessControlType.Allow));
        return security;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        NamedPipeServerStream CreatePipe(bool first) => NamedPipeServerStreamAcl.Create(
            PipeName(Environment.ProcessId), PipeDirection.Out, 2, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | (first ? PipeOptions.FirstPipeInstance : PipeOptions.None),
            0, 16384, CreateSecurity());
        NamedPipeServerStream pipe = CreatePipe(true);
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                try { await pipe.WaitForConnectionAsync(stoppingToken); }
                catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { break; }
                using NamedPipeServerStream connection = pipe;
                // Keep a listener alive so the pipe name cannot be taken over between readers.
                // Closing the connected handle after writing preserves buffered data for its reader.
                pipe = CreatePipe(false);
                try
                {
                    byte[] payload = JsonSerializer.SerializeToUtf8Bytes(new
                    {
                        protocol_version = 1,
                        process_id = Environment.ProcessId,
                        management_port = managementPort,
                        certificate_der = Convert.ToBase64String((currentCertificate?.Invoke() ?? certificate).RawData)
                    });
                    using CancellationTokenSource timeout = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                    timeout.CancelAfter(TimeSpan.FromSeconds(5));
                    await connection.WriteAsync(payload, timeout.Token);
                    await connection.WriteAsync("\n"u8.ToArray(), timeout.Token);
                    await connection.FlushAsync(timeout.Token);
                }
                catch (Exception error) when (error is IOException or OperationCanceledException)
                {
                    logger.LogDebug("Local identity reader disconnected or timed out.");
                }
            }
        }
        finally { pipe.Dispose(); }
    }
}
