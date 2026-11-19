// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.IO.Pipes;
using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.RateLimiting;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Hosting.Server;
using Microsoft.AspNetCore.Hosting.Server.Features;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Data.Sqlite;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using OpenIddict.Abstractions;
using OpenIddict.Validation.AspNetCore;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

public class ChatAuthenticationTests
{
    // Console approval cannot replace an existing Windows owner.
    [Fact]
    public void ConsoleApprovalCannotReplaceAnExistingWindowsOwner()
    {
        if (!OperatingSystem.IsWindows()) return;
        // A valid pending code cannot authorize a different account's grant.
        using var approval = new ChatLocalApproval("S-1-5-21-1-2-3-9999");
        string code = approval.Begin("request-digest");
        Assert.False(approval.ApproveFromConsole(code));
        Assert.Null(approval.Consume(code, "request-digest"));
    }

    // Deployment starts local o auth and persists configuration without native
    // settings.
    [Fact]
    public async Task DeploymentStartsLocalOAuthAndPersistsConfigurationWithoutNativeSettings()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-chat-runtime-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
        listener.Start(); int port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop();
        string pipeName = "RokoRAG.Agent.ChatApproval.Test." + Guid.NewGuid().ToString("N");
        Guid controller = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), Microsoft.Extensions.Logging.Abstractions.NullLogger<ChatRuntime>.Instance,
            pipeName) { IsControllerActive = id => id == controller };
        var desired = new ChatDeployment("native_single_user", "https://rokorag-test.invalid", port,
            IdentityMode: "native_single_user", PublicOAuth: true);
        try
        {
            await runtime.StartAsync(default);
            Assert.Equal(503, ((IStatusCodeHttpResult)await runtime.Check(new("unknown"), null, default)).StatusCode);
            await runtime.Configure(controller, desired, default);
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => OperatingSystem.IsWindows() ? runtime.Configure(Guid.NewGuid(), desired, default) : throw new PlatformNotSupportedException());
            using var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { BaseAddress = new($"http://127.0.0.1:{port}") };
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync("/local-info")).StatusCode);
            Assert.Equal(HttpStatusCode.NotFound, (await client.GetAsync("/controller/v1/storage-sources/chat/configuration")).StatusCode);
            string verifier = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            string challenge = WebEncoders.Base64UrlEncode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            var started = await client.GetAsync("/oauth/authorize?" + await new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["redirect_uri"] = ChatAuthentication.LocalRedirect,
                ["response_type"] = "code", ["scope"] = "rokorag.search offline_access", ["state"] = "local-state",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = desired.Issuer + "/mcp"
            }).ReadAsStringAsync());
            Assert.Equal(HttpStatusCode.Redirect, started.StatusCode);
            string pending = started.Headers.Location!.ToString();
            string approvalCode = QueryHelpers.ParseQuery(new Uri(client.BaseAddress, pending).Query)["approval"].ToString();
            Assert.Equal(401, ((IStatusCodeHttpResult)await runtime.Approve(Guid.NewGuid(), new(approvalCode), default)).StatusCode);
            Assert.Equal(409, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(new string('0', 32)), default)).StatusCode);
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(approvalCode), default)).StatusCode);
            Assert.Equal(409, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(approvalCode), default)).StatusCode);
            Assert.Equal(WindowsIdentity.GetCurrent().User!.Value, await File.ReadAllTextAsync(Path.Combine(directory, "chat-owner.txt")));
            var approved = await client.GetAsync(pending);
            Assert.Equal(HttpStatusCode.Redirect, approved.StatusCode);
            string code = QueryHelpers.ParseQuery(approved.Headers.Location!.Query)["code"].ToString();
            var response = await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["redirect_uri"] = ChatAuthentication.LocalRedirect,
                ["grant_type"] = "authorization_code", ["code"] = code, ["code_verifier"] = verifier
            }));
            Assert.Equal(HttpStatusCode.OK, response.StatusCode);
            using var body = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
            Assert.InRange(body.RootElement.GetProperty("expires_in").GetInt32(), 3599, 3600);
            string token = body.RootElement.GetProperty("access_token").GetString()!;
            string refreshToken = body.RootElement.GetProperty("refresh_token").GetString()!;
            await AssertRefreshTokensHaveNoFixedExpiration(directory);
            IResult validation = await runtime.Check(new(token), null, default);
            Assert.Equal(200, ((IStatusCodeHttpResult)validation).StatusCode);
            using (JsonDocument validated = JsonDocument.Parse(JsonSerializer.Serialize(
                ((IValueHttpResult)validation).Value)))
            {
                Assert.True(validated.RootElement.GetProperty("active").GetBoolean());
                Assert.False(validated.RootElement.TryGetProperty("userSid", out _));
            }
            await runtime.Configure(controller, desired, default); // Same deployment must not revoke the user.
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Check(new(token), null, default)).StatusCode);
            await runtime.StopAsync(default);
            await runtime.StartAsync(default); // Restores the durable grant for the same Windows owner.
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Check(new(token), null, default)).StatusCode);
            var refreshed = await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["grant_type"] = "refresh_token",
                ["refresh_token"] = refreshToken
            }));
            Assert.Equal(HttpStatusCode.OK, refreshed.StatusCode);
            using var refreshedBody = JsonDocument.Parse(await refreshed.Content.ReadAsStringAsync());
            Assert.NotEqual(refreshToken, refreshedBody.RootElement.GetProperty("refresh_token").GetString());
            await AssertRefreshTokensHaveNoFixedExpiration(directory);
            var reauthorization = await client.GetAsync("/oauth/authorize?" + await new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["redirect_uri"] = ChatAuthentication.LocalRedirect,
                ["response_type"] = "code", ["scope"] = "rokorag.search", ["state"] = "reauthorized",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = desired.Issuer + "/mcp"
            }).ReadAsStringAsync());
            Assert.Equal(HttpStatusCode.Redirect, reauthorization.StatusCode);
            var awaitingApproval = await client.GetAsync(reauthorization.Headers.Location);
            Assert.Equal(HttpStatusCode.OK, awaitingApproval.StatusCode);
            string nextApproval = QueryHelpers.ParseQuery(new Uri(client.BaseAddress, reauthorization.Headers.Location!).Query)["approval"].ToString();
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(nextApproval), default)).StatusCode);
            var explicitlyApproved = await client.GetAsync(reauthorization.Headers.Location);
            Assert.Equal(HttpStatusCode.Redirect, explicitlyApproved.StatusCode);
            Assert.Equal("reauthorized", QueryHelpers.ParseQuery(explicitlyApproved.Headers.Location!.Query)["state"].ToString());
            // A callback that fails before redeeming its code must not strand the durable grant.
            var retry = await client.GetAsync("/oauth/authorize?" + await new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["redirect_uri"] = ChatAuthentication.LocalRedirect,
                ["response_type"] = "code", ["scope"] = "rokorag.search", ["state"] = "retry-after-abandoned-code",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = desired.Issuer + "/mcp"
            }).ReadAsStringAsync());
            Assert.Equal(HttpStatusCode.Redirect, retry.StatusCode);
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync(retry.Headers.Location)).StatusCode);
            string retryApproval = QueryHelpers.ParseQuery(new Uri(client.BaseAddress, retry.Headers.Location!).Query)["approval"].ToString();
            Assert.Equal(200, ((IStatusCodeHttpResult)await runtime.Approve(controller, new(retryApproval), default)).StatusCode);
            var retryCallback = await client.GetAsync(retry.Headers.Location);
            Assert.Equal(HttpStatusCode.Redirect, retryCallback.StatusCode);
            var retryParameters = QueryHelpers.ParseQuery(retryCallback.Headers.Location!.Query);
            Assert.Equal("retry-after-abandoned-code", retryParameters["state"].ToString());
            var retryTokens = await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.LocalClientId, ["redirect_uri"] = ChatAuthentication.LocalRedirect,
                ["grant_type"] = "authorization_code", ["code"] = retryParameters["code"].ToString(), ["code_verifier"] = verifier
            }));
            Assert.Equal(HttpStatusCode.OK, retryTokens.StatusCode);
            await runtime.Configure(controller, new("disabled", IdentityMode: "native_single_user"), default);
            Assert.Equal(503, ((IStatusCodeHttpResult)await runtime.Check(new(token), null, default)).StatusCode);
        }
        finally { await runtime.StopAsync(default); }
    }

    // Rejects invalid issuer.
    [Theory]
    [InlineData("http://auth.example.test")]
    [InlineData("https://localhost")]
    public void RejectsInvalidIssuer(string issuer)
    {
        Assert.Throws<InvalidOperationException>(() => new ChatAuthenticationOptions
        { Enabled = true, Issuer = issuer, RedirectUri = "https://chatgpt.com/connector_platform_oauth_redirect" }.Validate());
    }

    // Chat gpt requires public o auth and rejects legacy tunnel resource.
    [Fact]
    public void ChatGptRequiresPublicOAuthAndRejectsLegacyTunnelResource()
    {
        const string tunnel = "https://tunnel-service.gateway.unified-0.internal.api.openai.org/v1/mcp/tunnel_test";
        var valid = new ChatAuthenticationOptions { Enabled = true, Issuer = "https://chatgpt.example.com", PublicOAuth = true };
        valid.Validate();
        Assert.Equal("https://chatgpt.example.com/mcp", valid.Resource);
        Assert.Throws<InvalidOperationException>(() => new ChatAuthenticationOptions
        { Enabled = true, Issuer = "https://auth.example.test" }.Validate());
        Assert.Throws<InvalidOperationException>(() => new ChatAuthenticationOptions
        { Enabled = true, Issuer = "https://auth.example.test", TunnelResource = tunnel, PublicOAuth = true }.Validate());
    }

    // Real o auth requires Windows approval pkce and active session.
    [Fact]
    public async Task RealOAuthRequiresWindowsApprovalPkceAndActiveSession()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-chat-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        using var rsa = RSA.Create(2048);
        var request = new CertificateRequest("CN=Chat tests", rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        using var certificate = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddDays(1));
        var options = new ChatAuthenticationOptions { Enabled = true, Issuer = "https://auth.example.test", PublicOAuth = true,
            RedirectUri = "https://chatgpt.com/connector_platform_oauth_redirect" };
        string pipeName = "RokoRAG.Agent.ChatApproval.Test." + Guid.NewGuid().ToString("N");
        var builder = WebApplication.CreateBuilder();
        builder.Logging.ClearProviders();
        builder.WebHost.UseUrls("http://127.0.0.1:0");
        ChatAuthentication.Configure(builder, options, directory, certificate, WindowsIdentity.GetCurrent().User!.Value,
            approvalPipeName: pipeName);
        builder.Services.AddSingleton<RokoRAG.Agent.Storage.StorageFileAccess>(_ => throw new InvalidOperationException());
        builder.Services.AddRateLimiter(o => o.AddFixedWindowLimiter("chat", x =>
        { x.PermitLimit = 100; x.Window = TimeSpan.FromSeconds(1); }));
        await using var app = builder.Build();
        app.Use(async (ctx, next) => { ctx.Request.Scheme = "https"; ctx.Request.Host = new("auth.example.test"); await next(ctx); });
        app.UseAuthentication(); app.UseRateLimiter();
        await ChatAuthentication.InitializeAsync(app, options);
        ChatAuthentication.Map(app, options);
        app.MapGet("/validate-test", async (HttpContext context, ChatLocalApproval approvals) =>
        {
            var result = await context.AuthenticateAsync(OpenIddictValidationAspNetCoreDefaults.AuthenticationScheme);
            return OperatingSystem.IsWindows() && result.Succeeded && approvals.IsActive(result.Principal?.GetClaim("sub"))
                ? Results.Ok() : Results.Unauthorized();
        });
        try
        {
            await app.StartAsync();
            string address = app.Services.GetRequiredService<IServer>().Features.Get<IServerAddressesFeature>()!.Addresses.Single();
            using var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { BaseAddress = new(address) };
            var discovery = await client.GetAsync("/.well-known/openid-configuration");
            Assert.Equal(HttpStatusCode.OK, discovery.StatusCode);
            Assert.Contains("S256", await discovery.Content.ReadAsStringAsync());
            string verifier = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            string challenge = WebEncoders.Base64UrlEncode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
            string url = "/oauth/authorize?" + await new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.ClientId, ["redirect_uri"] = options.RedirectUri,
                ["response_type"] = "code", ["scope"] = "rokorag.search offline_access", ["state"] = "test-state",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = options.Resource
            }).ReadAsStringAsync();
            Assert.Equal(HttpStatusCode.BadRequest, (await client.GetAsync(url.Replace("S256", "plain"))).StatusCode);
            Assert.Equal(HttpStatusCode.BadRequest, (await client.GetAsync(url.Replace("client_id=rokorag-chatgpt", "client_id=unregistered"))).StatusCode);
            var start = await client.GetAsync(url);
            Assert.True(start.StatusCode == HttpStatusCode.Redirect, await start.Content.ReadAsStringAsync());
            string pending = start.Headers.Location!.ToString();
            string code = QueryHelpers.ParseQuery(new Uri(client.BaseAddress!, pending).Query)["approval"].ToString();
            var unapproved = await client.GetAsync(pending);
            Assert.Equal(HttpStatusCode.OK, unapproved.StatusCode);
            string approvalPage = await unapproved.Content.ReadAsStringAsync();
            Assert.Contains("Approve access", approvalPage);
            Assert.DoesNotContain("http-equiv=\"refresh\"", approvalPage);
            Assert.Contains("Continue after approval", approvalPage);
            await Send(code, pipeName);
            var approved = await client.GetAsync(pending);
            Assert.Equal(HttpStatusCode.Redirect, approved.StatusCode);
            var callback = QueryHelpers.ParseQuery(approved.Headers.Location!.Query);
            Assert.Equal("test-state", callback["state"].ToString());
            string authorizationCode = callback["code"].ToString();
            Assert.NotEmpty(authorizationCode);
            async Task<HttpResponseMessage> Exchange(string value) => await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.ClientId, ["redirect_uri"] = options.RedirectUri,
                ["grant_type"] = "authorization_code", ["code"] = authorizationCode, ["code_verifier"] = value
            }));
            var tokenResponse = await Exchange(verifier);
            Assert.Equal(HttpStatusCode.OK, tokenResponse.StatusCode);
            using var tokens = JsonDocument.Parse(await tokenResponse.Content.ReadAsStringAsync());
            string token = tokens.RootElement.GetProperty("access_token").GetString()!;
            using var payload = JsonDocument.Parse(WebEncoders.Base64UrlDecode(token.Split('.')[1]));
            Assert.DoesNotContain("S-1-", payload.RootElement.GetRawText());
            client.DefaultRequestHeaders.Authorization = new("Bearer", token);
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync("/validate-test")).StatusCode);
            client.DefaultRequestHeaders.Authorization = new("Bearer", token + "corrupted");
            Assert.Equal(HttpStatusCode.Unauthorized, (await client.GetAsync("/validate-test")).StatusCode);
            client.DefaultRequestHeaders.Authorization = new("Bearer", token);
            await Send("REVOKE", pipeName);
            Assert.Equal(HttpStatusCode.Unauthorized, (await client.GetAsync("/validate-test")).StatusCode);
            client.DefaultRequestHeaders.Authorization = null;
            var refresh = await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = ChatAuthentication.ClientId, ["grant_type"] = "refresh_token",
                ["refresh_token"] = tokens.RootElement.GetProperty("refresh_token").GetString()!
            }));
            Assert.Equal(HttpStatusCode.BadRequest, refresh.StatusCode);
            var reused = await Exchange(verifier);
            Assert.Equal(HttpStatusCode.BadRequest, reused.StatusCode);
        }
        finally { await app.StopAsync(); }
    }

    private static async Task Send(string code, string pipeName)
    {
        if (!OperatingSystem.IsWindows()) return;
        using var pipe = new NamedPipeClientStream(".", pipeName, PipeDirection.InOut,
            PipeOptions.Asynchronous, TokenImpersonationLevel.Impersonation);
        await pipe.ConnectAsync(5000);
        await pipe.WriteAsync(Encoding.ASCII.GetBytes(code + "\n"));
        byte[] result = new byte[32];
        int count = await pipe.ReadAsync(result);
        Assert.Equal("OK\n", Encoding.ASCII.GetString(result, 0, count));
    }

    private static async Task AssertRefreshTokensHaveNoFixedExpiration(string directory)
    {
        await using var connection = new SqliteConnection("Data Source=" + Path.Combine(directory, "chat-tokens.db"));
        await connection.OpenAsync();
        await using var command = connection.CreateCommand();
        command.CommandText = """
            SELECT COUNT(*)
            FROM OpenIddictTokens
            WHERE Type = 'urn:ietf:params:oauth:token-type:refresh_token'
              AND ExpirationDate IS NOT NULL
            """;
        Assert.Equal(0L, (long)(await command.ExecuteScalarAsync())!);
    }
}
