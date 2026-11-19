// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

public class ClaudeChatTests
{
    // Claude callbacks are exact.
    [Theory]
    [InlineData("https://claude.ai/api/mcp/auth_callback", true)]
    [InlineData("https://claude.ai/api/mcp/auth_callback?evil=1", false)]
    [InlineData("https://claude.ai.evil.test/api/mcp/auth_callback", false)]
    [InlineData("https://chatgpt.com/connector_platform_oauth_redirect", false)]
    public void ClaudeCallbacksAreExact(string uri, bool accepted) =>
        Assert.Equal(accepted, new ChatAuthenticationOptions { Provider = "claude" }.AcceptsRedirect(uri));

    // Providers have independent approval tokens refresh and revocation.
    [Theory]
    [InlineData("claude")]
    [InlineData("direct")]
    public async Task ProvidersHaveIndependentApprovalTokensRefreshAndRevocation(string provider)
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-dual-chat-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var endpoints = new AgentEndpointOptions();
        var log = NullLogger<ChatRuntime>.Instance;
        Guid controller = Guid.NewGuid();
        var openai = new ChatRuntime(directory, endpoints, log, "RokoRAG.Test." + Guid.NewGuid().ToString("N")) { IsControllerActive = id => id == controller };
        // Unique pipes also allow parallel test runs.
        var claude = new ChatRuntime(Path.Combine(directory, "claude"), endpoints, log,
            "RokoRAG.Test." + Guid.NewGuid().ToString("N"), provider, directory) { IsControllerActive = id => id == controller };
        string callbackUri = provider == "direct" ? "http://127.0.0.1:34281/callback" : "https://claude.ai/api/mcp/auth_callback";
        var approvedClient = new DirectChatClient(Guid.NewGuid().ToString("N"), "Desktop", true,
            Guid.NewGuid().ToString("N"), [callbackUri]);
        string approved = JsonSerializer.Serialize(new[] { approvedClient });
        int Port()
        {
            var socket = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
            socket.Start(); int port = ((IPEndPoint)socket.LocalEndpoint).Port; socket.Stop(); return port;
        }
        int openaiPort = Port(), claudePort = Port();
        async Task<JsonElement> Exchange(ChatRuntime runtime, string operation, string body = "")
        {
            var result = await runtime.OAuth(controller, new(operation, body), default);
            Assert.Equal(200, ((IStatusCodeHttpResult)result).StatusCode);
            return JsonSerializer.SerializeToElement(((IValueHttpResult)result).Value);
        }
        async Task<JsonElement> Connect(ChatRuntime runtime, string origin, string callback, int port, bool remote)
        {
            var registration = await Exchange(runtime, "register", JsonSerializer.Serialize(new { redirect_uris = new[] { callback } }));
            Assert.Equal(201, registration.GetProperty("status").GetInt32());
            string clientId = registration.GetProperty("body").GetProperty("client_id").GetString()!;
            string verifier = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            string challenge = WebEncoders.Base64UrlEncode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            var values = new Dictionary<string, string> { ["client_id"] = clientId, ["redirect_uri"] = callback,
                ["response_type"] = "code", ["scope"] = "rokorag.search offline_access", ["state"] = "test",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = origin + "/mcp" };
            string query = await new FormUrlEncodedContent(values).ReadAsStringAsync();
            using var browser = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { BaseAddress = new($"http://127.0.0.1:{port}") };
            async Task<string> Authorize(string q)
            {
                if (remote)
                {
                    var result = await Exchange(runtime, "authorize", q);
                    Assert.Equal(302, result.GetProperty("status").GetInt32());
                    return result.GetProperty("location").GetString()!;
                }
                var response = await browser.GetAsync("/oauth/authorize?" + q);
                Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
                return response.Headers.Location!.OriginalString;
            }
            string pending = await Authorize(query);
            string approval = QueryHelpers.ParseQuery(new Uri(browser.BaseAddress, pending).Query)["approval"].ToString();
            // OpenAI's existing grant must not silently authorize the first Claude connection.
            var waiting = await browser.GetAsync(pending);
            Assert.Equal(HttpStatusCode.OK, waiting.StatusCode);
            Assert.Contains(remote ? (provider == "direct" ? "Direct MCP" : "Claude") : "OpenAI", await waiting.Content.ReadAsStringAsync());
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(approval), default)).StatusCode);
            string redirect = await Authorize(query + "&approval=" + approval);
            values = new() { ["grant_type"] = "authorization_code", ["client_id"] = clientId,
                ["redirect_uri"] = callback, ["code_verifier"] = verifier,
                ["code"] = QueryHelpers.ParseQuery(new Uri(redirect).Query)["code"].ToString() };
            string body = await new FormUrlEncodedContent(values).ReadAsStringAsync();
            var token = await Exchange(runtime, "token", body);
            Assert.Equal(200, token.GetProperty("status").GetInt32());
            var resultToken = token.GetProperty("body");
            values = new() { ["grant_type"] = "refresh_token", ["client_id"] = clientId,
                ["refresh_token"] = resultToken.GetProperty("refresh_token").GetString()! };
            var refreshed = await Exchange(runtime, "token", await new FormUrlEncodedContent(values).ReadAsStringAsync());
            Assert.Equal(200, refreshed.GetProperty("status").GetInt32());
            return JsonSerializer.SerializeToElement(new { clientId,
                access = refreshed.GetProperty("body").GetProperty("access_token").GetString(),
                refresh = refreshed.GetProperty("body").GetProperty("refresh_token").GetString() });
        }
        async Task<int?> Check(ChatRuntime runtime, string token) =>
            ((IStatusCodeHttpResult)await runtime.Check(new(token), null, default)).StatusCode;
        try
        {
            await openai.Configure(controller, new("native_single_user", "https://openai.example.test", openaiPort,
                IdentityMode: "native_single_user", PublicOAuth: true), default);
            var first = await Connect(openai, "https://openai.example.test", "https://chatgpt.com/connector/oauth/test", openaiPort, false);
            string firstToken = first.GetProperty("access").GetString()!;
            await claude.Configure(controller, new("native_single_user", "https://claude.example.test", claudePort,
                IdentityMode: "native_single_user", ApprovedClients: approved), default);
            if (provider == "direct")
            {
                var denied = await Exchange(claude, "register", JsonSerializer.Serialize(new { redirect_uris = new[] { "https://unapproved.test/callback" } }));
                Assert.Equal(400, denied.GetProperty("status").GetInt32());
            }
            Assert.Equal(200, await Check(openai, firstToken));
            var metadata = (await Exchange(claude, "metadata")).GetProperty("body");
            Assert.Equal("https://claude.example.test/oauth/authorize", metadata.GetProperty("authorization_endpoint").GetString());
            var second = await Connect(claude, "https://claude.example.test", callbackUri, claudePort, true);
            string secondToken = second.GetProperty("access").GetString()!;
            Assert.Equal(401, await Check(openai, secondToken));
            Assert.Equal(401, await Check(claude, firstToken));
            await claude.StopAsync(default);
            await claude.StartAsync(default);
            Assert.Equal(200, await Check(claude, secondToken));
            Assert.Equal(200, await Check(openai, firstToken));
            Assert.Equal(401, ((IStatusCodeHttpResult)await claude.Revoke(Guid.NewGuid(), default)).StatusCode);
            Assert.Equal(200, ((IStatusCodeHttpResult)await claude.Revoke(controller, default)).StatusCode);
            Assert.Equal(401, await Check(claude, secondToken));
            Assert.Equal(200, await Check(openai, firstToken));
            var revoked = await Exchange(claude, "token", await new FormUrlEncodedContent(new Dictionary<string, string> {
                ["grant_type"] = "refresh_token", ["client_id"] = second.GetProperty("clientId").GetString()!,
                ["refresh_token"] = second.GetProperty("refresh").GetString()! }).ReadAsStringAsync());
            Assert.Equal(400, revoked.GetProperty("status").GetInt32());
            if (provider == "direct")
            {
                var third = await Connect(claude, "https://claude.example.test", callbackUri, claudePort, true);
                await claude.Configure(controller, new("native_single_user", "https://claude.example.test", claudePort,
                    IdentityMode: "native_single_user", ApprovedClients: JsonSerializer.Serialize(new[] { approvedClient with { Enabled = false } })), default);
                Assert.Equal(401, await Check(claude, third.GetProperty("access").GetString()!));
                var denied = await Exchange(claude, "register", JsonSerializer.Serialize(new { redirect_uris = new[] { callbackUri } }));
                Assert.Equal(400, denied.GetProperty("status").GetInt32());
                var disabledRefresh = await Exchange(claude, "token", await new FormUrlEncodedContent(new Dictionary<string, string> {
                    ["grant_type"] = "refresh_token", ["client_id"] = third.GetProperty("clientId").GetString()!,
                    ["refresh_token"] = third.GetProperty("refresh").GetString()! }).ReadAsStringAsync());
                Assert.Equal(401, disabledRefresh.GetProperty("status").GetInt32());
                Assert.Equal(200, await Check(openai, firstToken));
            }
        }
        finally
        {
            await openai.StopAsync(default); await claude.StopAsync(default);
            Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
            Directory.Delete(directory, true);
        }
    }

    // Shared entra settings reach both providers without linking their runtimes.
    [Fact]
    public async Task SharedEntraSettingsReachBothProvidersWithoutLinkingTheirRuntimes()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-shared-chat-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(Path.Combine(directory, "claude"));
        Guid tenant = Guid.NewGuid(), application = Guid.NewGuid(), controller = Guid.NewGuid();
        await File.WriteAllTextAsync(Path.Combine(directory, "claude", "enterprise-chat.json"),
            JsonSerializer.Serialize(new EnterpriseChatSettings("entra", tenant.ToString(), application.ToString())));
        var endpoints = new AgentEndpointOptions();
        var log = NullLogger<ChatRuntime>.Instance;
        var openai = new ChatRuntime(directory, endpoints, log, "RokoRAG.Test." + Guid.NewGuid().ToString("N"));
        var claude = new ChatRuntime(Path.Combine(directory, "claude"), endpoints, log,
            "RokoRAG.Test." + Guid.NewGuid().ToString("N"), "claude", directory);
        int Port()
        {
            var socket = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
            socket.Start(); int port = ((IPEndPoint)socket.LocalEndpoint).Port; socket.Stop(); return port;
        }
        try
        {
            var initial = (IValueHttpResult)await openai.EnterpriseConfiguration(controller, null, default);
            Assert.Equal("native_single_user", JsonSerializer.SerializeToElement(initial.Value).GetProperty("Mode").GetString());
            int openaiPort = Port(), claudePort = Port();
            await openai.Configure(controller, new("native_single_user", "https://openai.example.test", openaiPort,
                IdentityMode: "entra", PublicOAuth: true), default);
            await claude.Configure(controller, new("native_single_user", "https://claude.example.test", claudePort,
                IdentityMode: "entra"), default);
            Assert.True(File.Exists(Path.Combine(directory, "enterprise-chat.json")));
            foreach (var runtime in new[] { openai, claude })
            {
                var resource = (IValueHttpResult)await runtime.OAuth(controller, new("resource", ""), default);
                var body = JsonSerializer.SerializeToElement(resource.Value).GetProperty("body");
                Assert.Contains(tenant.ToString(), body.GetProperty("authorization_servers")[0].GetString());
                Assert.Equal("api://" + application + "/rokorag.search", body.GetProperty("scopes_supported")[0].GetString());
            }
            await openai.StopAsync(default);
            var independent = (IValueHttpResult)await claude.OAuth(controller, new("resource", ""), default);
            Assert.Contains(tenant.ToString(), JsonSerializer.SerializeToElement(independent.Value)
                .GetProperty("body").GetProperty("authorization_servers")[0].GetString());
            Assert.Equal(400, ((IStatusCodeHttpResult)await openai.EnterpriseConfiguration(controller,
                new(new EnterpriseChatSettings()), default)).StatusCode);
            await claude.Configure(controller, new("native_single_user", "https://claude.example.test", claudePort,
                IdentityMode: "native_single_user"), default);
            string retained = await File.ReadAllTextAsync(Path.Combine(directory, "enterprise-chat.json"));
            Assert.Equal(400, ((IStatusCodeHttpResult)await claude.EnterpriseConfiguration(controller,
                new(new EnterpriseChatSettings("entra", tenant.ToString(), application.ToString())), default)).StatusCode);
            Assert.Equal(retained, await File.ReadAllTextAsync(Path.Combine(directory, "enterprise-chat.json")));
            var local = (IValueHttpResult)await claude.OAuth(controller, new("resource", ""), default);
            Assert.Equal("rokorag.search", JsonSerializer.SerializeToElement(local.Value)
                .GetProperty("body").GetProperty("scopes_supported")[0].GetString());
            Assert.Equal("entra", JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(directory,
                "enterprise-chat.json"))).RootElement.GetProperty("Mode").GetString());
            await claude.Configure(controller, new("native_single_user", "https://claude.example.test", claudePort,
                IdentityMode: "entra"), default);
            var restored = (IValueHttpResult)await claude.OAuth(controller, new("resource", ""), default);
            Assert.Contains(tenant.ToString(), JsonSerializer.SerializeToElement(restored.Value)
                .GetProperty("body").GetProperty("authorization_servers")[0].GetString());
        }
        finally
        {
            await openai.StopAsync(default); await claude.StopAsync(default);
            Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();
            Directory.Delete(directory, true);
        }
    }
}
