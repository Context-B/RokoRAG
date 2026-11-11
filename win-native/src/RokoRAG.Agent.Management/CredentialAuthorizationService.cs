// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text.Json;
using System.Runtime.Versioning;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Management;

public sealed record CredentialAuthorization(Guid RequestId, string UserCode,
    DateTimeOffset ExpiresAt, string State, string LaunchUri);
public sealed record CredentialAuthorizationStatus(DateTimeOffset ExpiresAt, string State);

public sealed class CredentialAuthorizationService(
    IStorageSourceManager sources, IWritableCredentialBroker credentials,
    ILogger<CredentialAuthorizationService> logger) : BackgroundService
{
    public const string PipeName = "RokoRAG.Agent.CredentialAuthorization";
    private static readonly TimeSpan Lifetime = TimeSpan.FromMinutes(5);
    private readonly ConcurrentDictionary<Guid, Pending> requests = new();

    public async ValueTask<CredentialAuthorization> CreateAsync(Guid sourceId, CancellationToken cancellationToken)
    {
        StorageSourceView? source = await sources.FindAsync(sourceId, cancellationToken);
        if (source is null || source.Source.Provider != StorageProviderKind.Smb)
            throw new StorageSourceNotFoundException(sourceId);
        foreach ((Guid staleId, Pending value) in requests.Where(item =>
                     item.Value.ExpiresAt <= DateTimeOffset.UtcNow || item.Value.SourceId == sourceId).ToArray())
            requests.TryRemove(staleId, out _);
        Guid id = Guid.NewGuid();
        string code;
        do { code = Convert.ToHexString(RandomNumberGenerator.GetBytes(4)); }
        while (requests.Values.Any(value => value.UserCode == code));
        Pending pending = new(sourceId, code, DateTimeOffset.UtcNow + Lifetime, "pending");
        requests[id] = pending;
        return View(id, pending);
    }

    public CredentialAuthorizationStatus? Find(Guid requestId)
    {
        if (!requests.TryGetValue(requestId, out Pending? value)) return null;
        if (value.ExpiresAt <= DateTimeOffset.UtcNow && value.State == "pending")
            requests[requestId] = value = value with { State = "expired" };
        return new(value.ExpiresAt, value.State);
    }

    [SupportedOSPlatform("windows")]
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        NamedPipeServerStream Create(bool first) => NamedPipeServerStreamAcl.Create(PipeName,
            PipeDirection.InOut, 2, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | (first ? PipeOptions.FirstPipeInstance : PipeOptions.None),
            4096, 4096, LocalStorageAccessService.CreateSecurity(
                PipeAccessRights.ReadWrite));
        NamedPipeServerStream listener = Create(true);
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                try { await listener.WaitForConnectionAsync(stoppingToken); }
                catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { break; }
                NamedPipeServerStream connection = listener;
                listener = Create(false);
                _ = HandleAsync(connection, stoppingToken);
            }
        }
        finally { listener.Dispose(); }
    }

    private async Task HandleAsync(NamedPipeServerStream pipe, CancellationToken stoppingToken)
    {
        using (pipe)
        {
            byte[] buffer = new byte[16384];
            try
            {
                using CancellationTokenSource timeout = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
                timeout.CancelAfter(TimeSpan.FromSeconds(15));
                int count = 0;
                while (count < buffer.Length)
                {
                    int read = await pipe.ReadAsync(buffer.AsMemory(count), timeout.Token);
                    if (read == 0) break;
                    count += read;
                    if (buffer[count - 1] == (byte)'\n') break;
                }
                if (count == 0 || buffer[count - 1] != (byte)'\n') return;
                Submission? input = JsonSerializer.Deserialize<Submission>(buffer.AsSpan(0, count));
                Pending? pending = null;
                Guid matchedId = input?.RequestId ?? requests.FirstOrDefault(item =>
                    string.Equals(item.Value.UserCode, input?.UserCode, StringComparison.OrdinalIgnoreCase)).Key;
                bool accepted = input is not null && matchedId != Guid.Empty && requests.TryGetValue(matchedId, out pending) &&
                    pending.State == "pending" && pending.ExpiresAt > DateTimeOffset.UtcNow &&
                    !string.IsNullOrWhiteSpace(input.Username) && !string.IsNullOrEmpty(input.Password);
                if (accepted)
                {
                    accepted = requests.TryUpdate(matchedId, pending! with { State = "saving" }, pending!);
                }
                if (accepted)
                {
                    byte[] secret = System.Text.Encoding.UTF8.GetBytes(input!.Password);
                    try
                    {
                        await credentials.StoreAsync(new(pending!.SourceId, CredentialPurpose.Storage, "smb"),
                            input.Username, secret, timeout.Token);
                        requests[matchedId] = pending with { State = "complete" };
                    }
                    finally { CryptographicOperations.ZeroMemory(secret); }
                }
                await pipe.WriteAsync(accepted ? "{\"ok\":true}\n"u8.ToArray() : "{\"ok\":false}\n"u8.ToArray(), timeout.Token);
            }
            catch (Exception error) when (error is IOException or OperationCanceledException or JsonException or ArgumentException or System.ComponentModel.Win32Exception)
            { logger.LogDebug("Credential authorization submission was rejected: {ErrorType}", error.GetType().Name); }
            finally { CryptographicOperations.ZeroMemory(buffer); }
        }
    }

    private static CredentialAuthorization View(Guid id, Pending value) => new(id, value.UserCode,
        value.ExpiresAt, value.State, $"rokorag-native:credentials?request={id:D}");
    private sealed record Pending(Guid SourceId, string UserCode, DateTimeOffset ExpiresAt, string State);
    private sealed record Submission(Guid? RequestId, string? UserCode, string Username, string Password);
}
