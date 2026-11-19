// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Net;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

public class ChatOAuthTunnelTests
{
    // Registration restricts callbacks.
    [Theory]
    [InlineData("https://chatgpt.com/connector/oauth/abc_123", true)]
    [InlineData("https://chatgpt.com/connector_platform_oauth_redirect", true)]
    [InlineData("https://chatgpt.com.evil.test/connector/oauth/abc", false)]
    [InlineData("http://chatgpt.com/connector/oauth/abc", false)]
    [InlineData("https://chatgpt.com:8443/connector/oauth/abc", false)]
    [InlineData("https://chatgpt.com/connector/oauth/abc?redirect=evil", false)]
    [InlineData("https://chatgpt.com/connector/oauth/", false)]
    public void RegistrationRestrictsCallbacks(string uri, bool accepted)
    {
        if (!OperatingSystem.IsWindows()) return;
        Assert.Equal(accepted, ChatAuthentication.IsChatGptRedirect(uri));
    }

    // Paired cloudflare o auth discovers registers exchanges and revokes.
    [Fact]
    public async Task PairedCloudflareOAuthDiscoversRegistersExchangesAndRevokes()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-oauth-tunnel-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
        listener.Start(); int port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop();
        string pipe = "RokoRAG.Test.OAuth." + Guid.NewGuid().ToString("N");
        Guid controller = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance, pipe) { IsControllerActive = id => id == controller };
        const string issuer = "https://rokorag-test.invalid";
        const string redirect = "https://chatgpt.com/connector/oauth/test-callback";
        const string resource = issuer + "/mcp";
        async Task<JsonElement> Exchange(string operation, string body = "")
        {
            var result = await runtime.OAuth(controller, new(operation, body), default);
            Assert.Equal(200, ((IStatusCodeHttpResult)result).StatusCode);
            return JsonSerializer.SerializeToElement(((IValueHttpResult)result).Value);
        }
        async Task Send(string code)
        {
            using var connection = new NamedPipeClientStream(".", pipe, PipeDirection.InOut,
                PipeOptions.Asynchronous, TokenImpersonationLevel.Impersonation);
            await connection.ConnectAsync(5000);
            await connection.WriteAsync(Encoding.ASCII.GetBytes(code + "\n"));
            byte[] bytes = new byte[32];
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
            int length = await connection.ReadAsync(bytes, timeout.Token);
            Assert.Equal("OK\n", Encoding.ASCII.GetString(bytes, 0, length));
        }
        try
        {
            var configured = JsonSerializer.SerializeToElement(await runtime.Configure(controller,
                new("native_single_user", issuer, port,
                    IdentityMode: "native_single_user", PublicOAuth: true), default));
            Assert.True(configured.GetProperty("publicOAuth").GetBoolean());
            Assert.Equal(401, ((IStatusCodeHttpResult)await runtime.OAuth(Guid.NewGuid(), new("metadata", ""), default)).StatusCode);
            Assert.Equal(400, ((IStatusCodeHttpResult)await runtime.OAuth(controller, new("arbitrary", ""), default)).StatusCode);
            var metadata = (await Exchange("metadata")).GetProperty("body");
            Assert.Equal(issuer + "/oauth/authorize", metadata.GetProperty("authorization_endpoint").GetString());
            Assert.Contains("S256", metadata.GetProperty("code_challenge_methods_supported").GetRawText());
            var rejected = await Exchange("register", JsonSerializer.Serialize(new { redirect_uris = new[] { "https://evil.test/callback" } }));
            Assert.Equal(400, rejected.GetProperty("status").GetInt32());
            var registration = await Exchange("register", JsonSerializer.Serialize(new { redirect_uris = new[] { redirect }, token_endpoint_auth_method = "none" }));
            Assert.Equal(201, registration.GetProperty("status").GetInt32());
            string clientId = registration.GetProperty("body").GetProperty("client_id").GetString()!;
            Assert.False(registration.GetProperty("body").TryGetProperty("client_secret", out _));
            string verifier = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            string challenge = WebEncoders.Base64UrlEncode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            using var browser = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { BaseAddress = new($"http://127.0.0.1:{port}") };
            string query = await new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = clientId, ["redirect_uri"] = redirect, ["response_type"] = "code",
                ["scope"] = "rokorag.search offline_access", ["state"] = "test-state",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = resource
            }).ReadAsStringAsync();
            var forwarded = await Exchange("authorize", query);
            Assert.Equal(302, forwarded.GetProperty("status").GetInt32());
            var forbidden = await browser.GetAsync("/oauth/authorize?" + query + "&resource=" + Uri.EscapeDataString(resource + "_other"));
            Assert.Contains("invalid_target", await forbidden.Content.ReadAsStringAsync());
            var start = await browser.GetAsync("/oauth/authorize?" + query);
            Assert.Equal(HttpStatusCode.Redirect, start.StatusCode);
            string pending = start.Headers.Location!.ToString();
            Assert.Equal(HttpStatusCode.OK, (await browser.GetAsync(pending)).StatusCode); // no code before approval
            string approvalCode = QueryHelpers.ParseQuery(new Uri(browser.BaseAddress, pending).Query)["approval"].ToString();
            Assert.Equal(401, ((IStatusCodeHttpResult)await runtime.Approve(Guid.NewGuid(), new(approvalCode), default)).StatusCode);
            Assert.Equal(409, ((IStatusCodeHttpResult)await runtime.Approve(controller, new("invalid"), default)).StatusCode);
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(approvalCode), default)).StatusCode);
            Assert.Equal(409, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(approvalCode), default)).StatusCode);
            var approved = await browser.GetAsync(pending);
            Assert.Equal(HttpStatusCode.Redirect, approved.StatusCode);
            var callback = QueryHelpers.ParseQuery(approved.Headers.Location!.Query);
            Assert.Equal("test-state", callback["state"].ToString());
            string code = callback["code"].ToString();
            string form = await new FormUrlEncodedContent(new Dictionary<string, string>
            { ["client_id"] = clientId, ["redirect_uri"] = redirect, ["grant_type"] = "authorization_code",
              ["code"] = code, ["code_verifier"] = verifier, ["resource"] = resource }).ReadAsStringAsync();
            var tokens = await Exchange("token", form);
            Assert.Equal(200, tokens.GetProperty("status").GetInt32());
            string token = tokens.GetProperty("body").GetProperty("access_token").GetString()!;
            using var claims = JsonDocument.Parse(WebEncoders.Base64UrlDecode(token.Split('.')[1]));
            Assert.Equal(resource, claims.RootElement.GetProperty("aud").GetString());
            string refresh = tokens.GetProperty("body").GetProperty("refresh_token").GetString()!;
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Check(new(token), null, default)).StatusCode);
            string refreshForm = await new FormUrlEncodedContent(new Dictionary<string, string>
            { ["client_id"] = clientId, ["grant_type"] = "refresh_token", ["refresh_token"] = refresh }).ReadAsStringAsync();
            var renewed = await Exchange("token", refreshForm);
            Assert.Equal(200, renewed.GetProperty("status").GetInt32());
            string renewedToken = renewed.GetProperty("body").GetProperty("access_token").GetString()!;
            string renewedRefresh = renewed.GetProperty("body").GetProperty("refresh_token").GetString()!;
            await Send("REVOKE");
            Assert.Equal(401, ((IStatusCodeHttpResult)await runtime.Check(new(renewedToken), null, default)).StatusCode);
            var denied = await Exchange("token", await new FormUrlEncodedContent(new Dictionary<string, string>
            { ["client_id"] = clientId, ["grant_type"] = "refresh_token", ["refresh_token"] = renewedRefresh }).ReadAsStringAsync());
            Assert.Equal(400, denied.GetProperty("status").GetInt32());
            var disabled = JsonSerializer.SerializeToElement(await runtime.Configure(controller,
                new("disabled", issuer, port, IdentityMode: "native_single_user"), default));
            Assert.False(disabled.GetProperty("publicOAuth").GetBoolean());
        }
        finally { await runtime.StopAsync(default); }
    }
}
