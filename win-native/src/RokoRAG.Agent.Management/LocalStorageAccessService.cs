// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using Microsoft.AspNetCore.Http;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace RokoRAG.Agent.Management;

/// <summary>Issues process-lifetime storage management access only to the runtime account and local administrators.</summary>
[SupportedOSPlatform("windows")]
public sealed class LocalStorageAccessService(
    ILogger<LocalStorageAccessService> logger) : BackgroundService
{
    public static string PipeName(int processId) => $"RokoRAG.Agent.StorageAccess.{processId}";

    private readonly byte[] secret = RandomNumberGenerator.GetBytes(32);

    public bool Authorizes(HttpContext context)
    {
        if (!context.Request.IsHttps) return false;
        string header = context.Request.Headers.Authorization.ToString();
        if (!header.StartsWith("Bearer ", StringComparison.Ordinal) || header.Length != 71) return false;
        try { return CryptographicOperations.FixedTimeEquals(secret, Convert.FromHexString(header[7..])); }
        catch (FormatException) { return false; }
    }

    public static PipeSecurity CreateSecurity(PipeAccessRights administratorRights = PipeAccessRights.Read)
    {
        PipeSecurity security = new();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
            PipeAccessRights.FullControl, AccessControlType.Deny));
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        security.AddAccessRule(new PipeAccessRule(identity.User!, PipeAccessRights.FullControl, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null),
            administratorRights, AccessControlType.Allow));
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
            PipeAccessRights.FullControl, AccessControlType.Allow));
        return security;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        byte[] payload = JsonSerializer.SerializeToUtf8Bytes(new
        {
            protocol_version = 1,
            process_id = Environment.ProcessId,
            access_token = Convert.ToHexString(secret)
        });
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
                    using CancellationTokenSource timeout = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                    timeout.CancelAfter(TimeSpan.FromSeconds(5));
                    await connection.WriteAsync(payload, timeout.Token);
                    await connection.WriteAsync("\n"u8.ToArray(), timeout.Token);
                    await connection.FlushAsync(timeout.Token);
                }
                catch (Exception error) when (error is IOException or OperationCanceledException)
                {
                    logger.LogDebug("Local storage authorization reader disconnected or timed out.");
                }
            }
        }
        finally { pipe.Dispose(); CryptographicOperations.ZeroMemory(payload); }
    }
    public override void Dispose() { CryptographicOperations.ZeroMemory(secret); base.Dispose(); }
}
