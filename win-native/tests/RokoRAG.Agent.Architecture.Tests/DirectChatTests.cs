using System.Text.Json;
using System.Net;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

public class DirectChatTests
{
    // Connections require independent consent and revoke across restart.
    [Fact]
    public async Task ConnectionsRequireIndependentConsentAndRevokeAcrossRestart()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-direct-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0);
        listener.Start(); int port = ((IPEndPoint)listener.LocalEndpoint).Port; listener.Stop();
        Guid controller = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance,
            "RokoRAG.Direct.Test." + Guid.NewGuid().ToString("N"), "direct") { IsControllerActive = id => id == controller };
        const string callback = "http://127.0.0.1:4000/callback";
        var application = new DirectChatClient(Guid.NewGuid().ToString("N"), "Desktop", true, Guid.NewGuid().ToString("N"), [callback]);
        var desired = new ChatDeployment("native_single_user", "https://direct-test.invalid:9443", port,
            IdentityMode: "native_single_user", ApprovedClients: JsonSerializer.Serialize(new[] { application }));
        using var client = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseProxy = false }) { BaseAddress = new($"http://127.0.0.1:{port}") };
        int Status(IResult result) => ((IStatusCodeHttpResult)result).StatusCode!.Value;
        async Task<string> Register(string redirect = callback)
        {
            var response = await client.PostAsJsonAsync("/oauth/register", new { redirect_uris = new[] { redirect }, token_endpoint_auth_method = "none" });
            Assert.Equal(HttpStatusCode.Created, response.StatusCode);
            return (await response.Content.ReadFromJsonAsync<JsonElement>()).GetProperty("client_id").GetString()!;
        }
        string verifier = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
        string challenge = WebEncoders.Base64UrlEncode(SHA256.HashData(Encoding.ASCII.GetBytes(verifier)));
        async Task<string> Begin(string id, string redirect = callback)
        {
            var response = await client.GetAsync("/oauth/authorize?" + await new FormUrlEncodedContent(new Dictionary<string, string> {
                ["client_id"] = id, ["redirect_uri"] = redirect, ["response_type"] = "code", ["scope"] = "rokorag.search offline_access",
                ["code_challenge"] = challenge, ["code_challenge_method"] = "S256", ["resource"] = desired.Issuer + "/mcp"
            }).ReadAsStringAsync());
            Assert.Equal(HttpStatusCode.Redirect, response.StatusCode);
            return response.Headers.Location!.ToString();
        }
        async Task<(string Access, string Refresh)> Authorize(string id, string pending, string redirect = callback)
        {
            string code = QueryHelpers.ParseQuery(new Uri(client.BaseAddress!, pending).Query)["approval"].ToString();
            Assert.Equal(200, Status(await runtime.Approve(controller, new(code), default)));
            var authorized = await client.GetAsync(pending);
            Assert.Equal(HttpStatusCode.Redirect, authorized.StatusCode);
            var response = await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string> {
                ["client_id"] = id, ["redirect_uri"] = redirect, ["grant_type"] = "authorization_code",
                ["code"] = QueryHelpers.ParseQuery(authorized.Headers.Location!.Query)["code"].ToString(), ["code_verifier"] = verifier
            }));
            Assert.Equal(HttpStatusCode.OK, response.StatusCode);
            var tokens = await response.Content.ReadFromJsonAsync<JsonElement>();
            return (tokens.GetProperty("access_token").GetString()!, tokens.GetProperty("refresh_token").GetString()!);
        }
        async Task<JsonElement> List()
        {
            var response = await runtime.Connections(controller, new("list"), default);
            Assert.Equal(200, Status(response));
            return JsonSerializer.SerializeToElement(((IValueHttpResult)response).Value, new JsonSerializerOptions(JsonSerializerDefaults.Web));
        }
        async Task<HttpResponseMessage> Refresh(string id, string refresh) => await client.PostAsync("/oauth/token", new FormUrlEncodedContent(new Dictionary<string, string> {
            ["client_id"] = id, ["grant_type"] = "refresh_token", ["refresh_token"] = refresh
        }));
        try
        {
            await runtime.Configure(controller, desired, default);
            string first = await Register(), second = await Register();
            var a = await Authorize(first, await Begin(first));
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync(await Begin(first))).StatusCode); // Knowing a public client ID cannot silently obtain new tokens.
            string pending = await Begin(second);
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync(pending)).StatusCode); // First grant must not approve this client.
            Assert.Equal(401, Status(await runtime.Connections(Guid.NewGuid(), new("list"), default)));
            var b = await Authorize(second, pending);
            Assert.Equal(200, Status(await runtime.Check(new(a.Access), null, default)));
            Assert.Equal(200, Status(await runtime.Check(new(b.Access), null, default)));
            var connections = (await List()).GetProperty("connections");
            Assert.Equal(2, connections.GetArrayLength());
            string firstGrant = connections[0].GetProperty("id").GetString()!;
            Assert.Equal(200, Status(await runtime.Connections(controller, new("rename", firstGrant, "My laptop"), default)));
            await runtime.StopAsync(default);
            await runtime.StartAsync(default);
            Assert.Equal("My laptop", (await List()).GetProperty("connections")[0].GetProperty("name").GetString());
            Assert.Equal(200, Status(await runtime.Check(new(a.Access), null, default)));
            Assert.Equal(200, Status(await runtime.Connections(controller, new("revoke", firstGrant), default)));
            Assert.Equal(401, Status(await runtime.Check(new(a.Access), null, default)));
            Assert.Null(await runtime.ResolveSidAsync(a.Access, default));
            Assert.Equal(HttpStatusCode.BadRequest, (await Refresh(first, a.Refresh)).StatusCode);
            Assert.Equal(200, Status(await runtime.Check(new(b.Access), null, default)));
            Assert.Equal(HttpStatusCode.OK, (await Refresh(second, b.Refresh)).StatusCode);
            await runtime.StopAsync(default);
            await runtime.StartAsync(default);
            Assert.Equal(401, Status(await runtime.Check(new(a.Access), null, default)));
            Assert.Equal(200, Status(await runtime.Check(new(b.Access), null, default)));
            Assert.Equal(HttpStatusCode.OK, (await client.GetAsync(await Begin(first))).StatusCode); // Revoked client needs consent again.
            var changedIntegration = application with { Generation = Guid.NewGuid().ToString("N") };
            desired = desired with { ApprovedClients = JsonSerializer.Serialize(new[] { changedIntegration }) };
            await runtime.Configure(controller, desired, default);
            Assert.Empty((await List()).GetProperty("connections").EnumerateArray());
            Assert.Equal(401, Status(await runtime.Check(new(b.Access), null, default)));
            string third = await Register();
            var c = await Authorize(third, await Begin(third));
            // Removing one desktop integration revokes its access and refresh
            // tokens while preserving the other application's authorization.
            const string otherCallback = "http://127.0.0.1:4000/other/callback";
            var otherApplication = new DirectChatClient(Guid.NewGuid().ToString("N"), "Other desktop", true,
                Guid.NewGuid().ToString("N"), [otherCallback]);
            desired = desired with { ApprovedClients = JsonSerializer.Serialize(new[] { changedIntegration, otherApplication }) };
            await runtime.Configure(controller, desired, default);
            string otherClient = await Register(otherCallback);
            var otherTokens = await Authorize(otherClient, await Begin(otherClient, otherCallback), otherCallback);
            desired = desired with { ApprovedClients = JsonSerializer.Serialize(new[] { otherApplication }) };
            await runtime.Configure(controller, desired, default);
            Assert.Equal(401, Status(await runtime.Check(new(c.Access), null, default)));
            Assert.Equal(HttpStatusCode.Unauthorized, (await Refresh(third, c.Refresh)).StatusCode);
            Assert.Equal(200, Status(await runtime.Check(new(otherTokens.Access), null, default)));
            Assert.Equal(HttpStatusCode.OK, (await Refresh(otherClient, otherTokens.Refresh)).StatusCode);
            // Re-adding the same callbacks cannot revive removed credentials.
            changedIntegration = changedIntegration with { Id = Guid.NewGuid().ToString("N"), Generation = Guid.NewGuid().ToString("N") };
            desired = desired with { ApprovedClients = JsonSerializer.Serialize(new[] { changedIntegration, otherApplication }) };
            await runtime.Configure(controller, desired, default);
            Assert.Equal(401, Status(await runtime.Check(new(c.Access), null, default)));
            await runtime.Disconnect(controller);
            await runtime.Configure(controller, desired, default);
            Assert.Empty((await List()).GetProperty("connections").EnumerateArray());
            Assert.Equal(401, Status(await runtime.Check(new(c.Access), null, default)));
        }
        finally { await runtime.StopAsync(default); Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools(); Directory.Delete(directory, true); }
    }

    // Existing direct and tunnel grants require approval for new connections.
    [Fact]
    public async Task ExistingDirectAndTunnelGrantsRequireApprovalForNewConnections()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-grant-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        using var identity = WindowsIdentity.GetCurrent();
        string owner = identity.User!.Value, oldSubject = Guid.NewGuid().ToString("N");
        string path = Path.Combine(directory, "chat-grant.v1");
        File.WriteAllText(path, "key\n" + oldSubject + "\n" + owner);
        using var direct = new ChatLocalApproval(owner, pipeName: "RokoRAG.Direct.Test." + Guid.NewGuid().ToString("N"), grantFile: path, grantKey: "key", perConnection: true);
        using var tunnel = new ChatLocalApproval(owner, pipeName: "RokoRAG.Tunnel.Test." + Guid.NewGuid().ToString("N"), grantFile: path, grantKey: "key");
        try
        {
            await direct.StartAsync(default);
            await tunnel.StartAsync(default);
            Assert.True(direct.LegacyDirectApproval);
            Assert.False(direct.IsActive(oldSubject, "client"));
            string directCode = direct.Begin("digest", "client");
            Assert.Null(direct.Consume(directCode, "digest"));
            Assert.True(direct.ApproveFromConsole(directCode));
            string? directSubject = direct.Consume(directCode, "digest");
            Assert.NotNull(directSubject);
            Assert.NotEqual(oldSubject, directSubject);
            Assert.True(direct.IsActive(directSubject, "client"));
            Assert.Null(direct.Consume(directCode, "digest"));
            string tunnelCode = tunnel.Begin("digest");
            Assert.Null(tunnel.Consume(tunnelCode, "digest"));
            Assert.True(tunnel.ApproveFromConsole(tunnelCode));
            Assert.Equal(oldSubject, tunnel.Consume(tunnelCode, "digest"));
            Assert.Null(tunnel.Consume(tunnelCode, "digest"));
            Assert.Null(tunnel.Consume(tunnel.Begin("next-digest"), "next-digest"));
        }
        finally { await direct.StopAsync(default); await tunnel.StopAsync(default); Directory.Delete(directory, true); }
    }

    // Callback boundaries.
    [Theory]
    [InlineData("https://client.example/callback", true)]
    [InlineData("http://client.example/callback", false)]
    [InlineData("http://localhost/callback", false)]
    [InlineData("http://127.0.0.1:4000/callback", true)]
    [InlineData("http://[::1]:4000/callback", true)]
    [InlineData("https://user:password@client.example/callback", false)]
    [InlineData("https://client.example/callback#fragment", false)]
    [InlineData("https://client.example/callback?query=1", false)]
    public void CallbackBoundaries(string value, bool expected) => Assert.Equal(expected, DirectChatClients.ValidRedirect(value));

    // Changing loopback port requires explicit approval and does not change other
    // components.
    [Fact]
    public void ChangingLoopbackPortRequiresExplicitApprovalAndDoesNotChangeOtherComponents()
    {
        const string callback = "http://127.0.0.1:4000/callback";
        var client = new DirectChatClient(Guid.NewGuid().ToString("N"), "Desktop", true, Guid.NewGuid().ToString("N"), [callback]);
        ChatAuthenticationOptions Options(DirectChatClient value) => new() { Provider = "direct", ApprovedClients = JsonSerializer.Serialize(new[] { value }) };
        Assert.True(Options(client).AcceptsRedirect(callback));
        Assert.False(Options(client).AcceptsRedirect("http://127.0.0.1:9999/callback"));
        client = client with { AllowVariableLoopbackPort = true };
        Assert.True(Options(client).AcceptsRedirect("http://127.0.0.1:9999/callback"));
        Assert.False(Options(client).AcceptsRedirect("http://127.0.0.2:9999/callback"));
        Assert.False(Options(client).AcceptsRedirect("http://127.0.0.1:9999/other"));
        Assert.False(Options(client).AcceptsRedirect("https://127.0.0.1:9999/callback"));
        string id = DirectChatClients.Prefix(client) + Guid.NewGuid().ToString("N");
        Assert.True(Options(client).AcceptsClient(id));
        Assert.False(Options(client with { Enabled = false }).AcceptsClient(id));
        Assert.False(Options(client with { Generation = Guid.NewGuid().ToString("N") }).AcceptsClient(id));
        Assert.False(Options(client).AcceptsClient("rokorag-claude-test"));
    }
}
