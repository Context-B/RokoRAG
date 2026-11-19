// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Net;
using System.Text.Json;
using Microsoft.AspNetCore.DataProtection;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Host;
using RokoRAG.Agent.Transport;

namespace RokoRAG.Agent.Architecture.Tests;

public class SourceDocumentTests
{
    // Direct browser sessions do not fall back to tunnel identity when disabled or
    // renamed.
    [Fact]
    public async Task DirectBrowserSessionsDoNotFallBackToTunnelIdentityWhenDisabledOrRenamed()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-direct-browser-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        int Port()
        {
            var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
            listener.Start(); int port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop(); return port;
        }
        Guid controller = Guid.NewGuid();
        var tunnel = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance,
            "RokoRAG.Test." + Guid.NewGuid().ToString("N"));
        var direct = new ChatRuntime(Path.Combine(directory, "direct"), new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance,
            "RokoRAG.Test." + Guid.NewGuid().ToString("N"), "direct", directory);
        var config = new ChatDeployment("native_single_user", "https://direct.example.com", Port(), IdentityMode: "native_single_user");
        try
        {
            await tunnel.Configure(controller, new("native_single_user", "https://tunnel.example.com", Port(), IdentityMode: "native_single_user", PublicOAuth: true), default);
            await direct.Configure(controller, config, default);
            var browser = new DocumentBrowserSessions(directory, tunnel, id => id == controller, direct: direct);
            var response = JsonSerializer.SerializeToElement(await browser.Execute(controller,
                new("begin", config.Issuer, Document: Guid.NewGuid().ToString()), default));
            string cookie = response.GetProperty("session").GetString()!;
            await browser.Execute(controller, new("approve", Code: response.GetProperty("approval").GetString()!), default);
            Assert.NotNull(await browser.ResolveSidAsync(cookie, default));
            await direct.Configure(controller, config with { Mode = "disabled" }, default);
            Assert.Null(await browser.ResolveSidAsync(cookie, default));
            await direct.Configure(controller, config with { Issuer = "https://renamed.example.com" }, default);
            Assert.Null(await browser.ResolveSidAsync(cookie, default));
            Assert.Equal("native_single_user", (await tunnel.BrowserSettings(default)).Mode);
        }
        finally
        {
            await direct.StopAsync(default); await tunnel.StopAsync(default);
            Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
            Directory.Delete(directory, true);
        }
    }

    // Ranges are bounded.
    [Theory]
    [InlineData("", 10, 0, 10, false)]
    [InlineData("bytes=2-5", 10, 2, 4, true)]
    [InlineData("bytes=2-", 10, 2, 8, true)]
    [InlineData("bytes=-4", 10, 6, 4, true)]
    [InlineData("bytes=-99", 10, 0, 10, true)]
    [InlineData("bytes=0-99", 10, 0, 10, true)]
    public void RangesAreBounded(string value, long size, long offset, long length, bool partial) =>
        Assert.Equal((offset, length, partial), SourceRange.Parse(value, size));

    // Invalid ranges are rejected.
    [Theory]
    [InlineData("bytes=10-")]
    [InlineData("bytes=5-2")]
    [InlineData("bytes=-0")]
    [InlineData("bytes=0-1,3-4")]
    [InlineData("bytes=+1-2")]
    [InlineData("bytes=0-9223372036854775808")]
    public void InvalidRangesAreRejected(string value) => Assert.Throws<SourceRangeException>(() => SourceRange.Parse(value, 10));

    // Browser requires separate approval persists encrypted and revokes
    // independently.
    [Fact]
    public async Task BrowserRequiresSeparateApprovalPersistsEncryptedAndRevokesIndependently()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-browser-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
        listener.Start(); int port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop();
        Guid controller = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance,
            "RokoRAG.Browser.Test." + Guid.NewGuid().ToString("N")) { IsControllerActive = id => id == controller };
        try
        {
            await runtime.Configure(controller, new("native_single_user", "https://test.example.com", port, IdentityMode: "native_single_user", PublicOAuth: true), default);
            var browser = new DocumentBrowserSessions(directory, runtime, id => id == controller);
            async Task<JsonElement> Run(DocumentBrowserSessions service, string operation, string session = "", string code = "") =>
                JsonSerializer.SerializeToElement(await service.Execute(controller, new(operation, "https://test.example.com", session, code,
                    Document: Guid.NewGuid().ToString()), default));
            var first = await Run(browser, "begin");
            string cookie = first.GetProperty("session").GetString()!;
            Assert.Null(await browser.ResolveSidAsync(cookie, default));
            await Run(browser, "approve", code: first.GetProperty("approval").GetString()!);
            string? sid = await browser.ResolveSidAsync(cookie, default);
            Assert.NotNull(sid);
            var second = await Run(browser, "begin");
            Assert.Null(await browser.ResolveSidAsync(second.GetProperty("session").GetString()!, default));
            string store = Path.Combine(directory, "document-browser-sessions.v2");
            byte[] encrypted = File.ReadAllBytes(store);
            Assert.DoesNotContain(cookie, System.Text.Encoding.UTF8.GetString(encrypted));
            var restarted = new DocumentBrowserSessions(directory, runtime, id => id == controller);
            Assert.Equal(sid, await restarted.ResolveSidAsync(cookie, default));
            // A valid legacy store must not restore pre-login browser approvals.
            using var certificate = new AgentCertificateStore(Path.Combine(directory, "document-browser-signing"), encryption: true).LoadOrCreate();
            var protection = DataProtectionProvider.Create(new DirectoryInfo(Path.Combine(directory, "document-browser-keys")),
                builder => builder.ProtectKeysWithCertificate(certificate).UnprotectKeysWithAnyCertificate(certificate));
            byte[] plaintext = protection.CreateProtector("RokoRAG.DocumentBrowserSessions.v2").Unprotect(encrypted);
            try
            {
                byte[] legacy = protection.CreateProtector("RokoRAG.DocumentBrowserSessions.v1").Protect(plaintext);
                File.WriteAllBytes(Path.Combine(directory, "document-browser-sessions.v1"), legacy);
            }
            finally { System.Security.Cryptography.CryptographicOperations.ZeroMemory(plaintext); }
            File.Delete(store);
            var upgraded = new DocumentBrowserSessions(directory, runtime, id => id == controller);
            Assert.Null(await upgraded.ResolveSidAsync(cookie, default));
            File.WriteAllBytes(store, encrypted);
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => OperatingSystem.IsWindows()
                ? restarted.Execute(Guid.NewGuid(), new("revoke"), default) : throw new PlatformNotSupportedException());
            await Run(restarted, "revoke");
            Assert.Null(await restarted.ResolveSidAsync(cookie, default));
            Assert.Equal("native_single_user", (await runtime.BrowserSettings(default)).Mode);
        }
        finally
        {
            await runtime.StopAsync(default);
            Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
            Directory.Delete(directory, true);
        }
    }
}
