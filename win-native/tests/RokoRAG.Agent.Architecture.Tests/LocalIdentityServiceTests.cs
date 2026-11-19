// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Architecture.Tests;

[SupportedOSPlatform("windows")]
public sealed class LocalIdentityServiceTests
{
    // Repeated local readers receive only public identity.
    [Fact]
    public async Task Repeated_local_readers_receive_only_public_identity()
    {
        using RSA key = RSA.Create(2048);
        CertificateRequest request = new("CN=identity test", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        using X509Certificate2 certificate = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddDays(1));
        using X509Certificate2 renewed = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddDays(2));
        X509Certificate2 current = certificate;
        using LocalIdentityService service = new(certificate, 7443, NullLogger<LocalIdentityService>.Instance, () => current);
        await service.StartAsync(CancellationToken.None);
        try
        {
            for (int attempt = 0; attempt < 3; attempt++)
            {
                if (attempt > 0) current = renewed;
                using NamedPipeClientStream client = new(".", LocalIdentityService.PipeName(Environment.ProcessId),
                    PipeDirection.In, PipeOptions.Asynchronous, TokenImpersonationLevel.Anonymous);
                await client.ConnectAsync(5000);
                using StreamReader reader = new(client);
                using CancellationTokenSource timeout = new(TimeSpan.FromSeconds(5));
                string payload = await reader.ReadToEndAsync(timeout.Token);
                using JsonDocument json = JsonDocument.Parse(payload);
                Assert.Equal(4, json.RootElement.EnumerateObject().Count());
                Assert.Equal(1, json.RootElement.GetProperty("protocol_version").GetInt32());
                Assert.Equal(Environment.ProcessId, json.RootElement.GetProperty("process_id").GetInt32());
                Assert.Equal(7443, json.RootElement.GetProperty("management_port").GetInt32());
                Assert.Equal(current.RawData, Convert.FromBase64String(json.RootElement.GetProperty("certificate_der").GetString()!));
            }
        }
        finally { await service.StopAsync(CancellationToken.None); }
    }

    // Pipe ACL allows local public reads but denies network access.
    [Fact]
    public void Pipe_acl_allows_local_public_reads_but_denies_network_access()
    {
        PipeSecurity security = LocalIdentityService.CreateSecurity();
        Assert.True(security.AreAccessRulesProtected);
        PipeAccessRule[] rules = security.GetAccessRules(true, true, typeof(SecurityIdentifier)).Cast<PipeAccessRule>().ToArray();
        Assert.Contains(rules, rule => rule.IdentityReference.Value == "S-1-5-2" && rule.AccessControlType == AccessControlType.Deny);
        PipeAccessRule readers = Assert.Single(rules, rule => rule.IdentityReference.Value == "S-1-5-11");
        Assert.Equal(PipeAccessRights.Read, readers.PipeAccessRights & ~PipeAccessRights.Synchronize);
    }
}
