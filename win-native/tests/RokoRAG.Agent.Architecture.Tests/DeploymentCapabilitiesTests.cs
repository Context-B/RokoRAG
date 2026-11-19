// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Text.Json;
using Microsoft.AspNetCore.Builder;
using Microsoft.Extensions.DependencyInjection;
using RokoRAG.Agent.Management;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class DeploymentCapabilitiesTests
{
    // Capabilities advertises registration only when initialized.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task Capabilities_advertises_registration_only_when_initialized(bool initialized)
    {
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-capabilities-" + Guid.NewGuid());
        Directory.CreateDirectory(directory);
        var keys = new Dictionary<string, byte[]>();
        using NativeTrustAuthority registrations = new(directory, (name, create) => {
            var key = System.Security.Cryptography.RSA.Create(3072);
            if (create) keys[name] = key.ExportRSAPrivateKey();
            else key.ImportRSAPrivateKey(keys[name], out _);
            return key;
        }, audit: TestAudit.Create());
        WebApplicationBuilder builder = WebApplication.CreateBuilder();
        if (initialized) builder.Services.AddSingleton(registrations);
        // The metadata route must not resolve or mutate storage services.
        builder.Services.AddSingleton<IStorageSourceManager>(_ =>
            throw new InvalidOperationException("Metadata must not access storage."));
        await using WebApplication app = builder.Build();
        app.Urls.Add("http://127.0.0.1:0");
        app.MapRokoRAGManagementEndpoints();
        await app.StartAsync();
        try
        {
            using HttpClient client = new();
            using HttpResponseMessage response = await client.GetAsync(
                app.Urls.Single() + "/management/deployment/capabilities");
            response.EnsureSuccessStatusCode();
            using JsonDocument document = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
            JsonElement metadata = document.RootElement;
            Assert.Equal("rokorag-native-agent", metadata.GetProperty("agent").GetString());
            Assert.Equal(3, metadata.GetProperty("protocol_version").GetInt32());
            Assert.False(string.IsNullOrWhiteSpace(metadata.GetProperty("release").GetString()));
            Assert.Equal(initialized ? new[] { "pairing-v3" } : Array.Empty<string>(),
                metadata.GetProperty("capabilities").EnumerateArray().Select(item => item.GetString()));
        }
        finally
        {
            await app.StopAsync();
            registrations.Dispose();
            Directory.Delete(directory, true);
        }
    }
}
