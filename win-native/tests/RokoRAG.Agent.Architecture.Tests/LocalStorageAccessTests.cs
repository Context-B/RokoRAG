// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text.Json;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Architecture.Tests;

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class LocalStorageAccessTests
{
    // Local pipe token authorizes HTTPS only and is unique per service instance.
    [Fact]
    public async Task Local_pipe_token_authorizes_https_only_and_is_unique_per_service_instance()
    {
        if (!OperatingSystem.IsWindows()) return;
        using LocalStorageAccessService service = new(NullLogger<LocalStorageAccessService>.Instance);
        using LocalStorageAccessService other = new(NullLogger<LocalStorageAccessService>.Instance);
        await service.StartAsync(default);
        try
        {
            using NamedPipeClientStream pipe = new(".", LocalStorageAccessService.PipeName(Environment.ProcessId),
                PipeDirection.In, PipeOptions.Asynchronous, TokenImpersonationLevel.Anonymous);
            await pipe.ConnectAsync(5000);
            using StreamReader reader = new(pipe);
            using JsonDocument json = JsonDocument.Parse((await reader.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(5)))!);
            string token = json.RootElement.GetProperty("access_token").GetString()!;
            DefaultHttpContext context = new();
            context.Request.Scheme = "https";
            Assert.False(service.Authorizes(context));
            context.Request.Headers.Authorization = "Bearer " + token;
            Assert.True(service.Authorizes(context));
            Assert.False(other.Authorizes(context));
            context.Request.Scheme = "http";
            Assert.False(service.Authorizes(context));
            PipeAccessRule[] rules = LocalStorageAccessService.CreateSecurity().GetAccessRules(true, true, typeof(SecurityIdentifier))
                .Cast<PipeAccessRule>().ToArray();
            Assert.DoesNotContain(rules, r => r.IdentityReference.Value == "S-1-5-11");
            Assert.Contains(rules, r => r.IdentityReference.Value == "S-1-5-2" && r.AccessControlType == AccessControlType.Deny);
        }
        finally { await service.StopAsync(default); }
    }
}
