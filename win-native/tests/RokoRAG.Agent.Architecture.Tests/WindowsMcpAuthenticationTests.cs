using System.Text.Json;
using System.Security.Principal;
using Microsoft.AspNetCore.Http;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class WindowsMcpAuthenticationTests
{
    private const string Resource = "https://rag.example/mcp";
    private sealed class Clock : TimeProvider
    {
        public DateTimeOffset Now = DateTimeOffset.UtcNow;
        public override DateTimeOffset GetUtcNow() => Now;
    }
    private static string Body(string session = "", string blob = "", string proof = "") =>
        JsonSerializer.Serialize(new { resource = Resource, session, blob, proof });
    private static string Session(WindowsMcpAuthentication.Reply reply) =>
        JsonSerializer.SerializeToElement(reply.Body).GetProperty("session").GetString()!;

    // Discovers receiver from Windows rather than public MCP hostname.
    [Fact]
    public void DiscoversReceiverFromWindowsRatherThanPublicMcpHostname()
    {
        using var auth = new WindowsMcpAuthentication(Resource, () => true);
        var reply = auth.Process(Body());
        Assert.Equal(200, reply.Status);
        var body = JsonSerializer.SerializeToElement(reply.Body);
        Assert.Equal(3, body.GetProperty("protocol").GetInt32());
        Assert.Equal("HTTP/" + Environment.MachineName, body.GetProperty("target").GetString());
    }

    // Rejects claims malformed input and unpaired callers.
    [Fact]
    public void RejectsClaimsMalformedInputAndUnpairedCallers()
    {
        using var auth = new WindowsMcpAuthentication(Resource, () => true);
        foreach (string input in new[] { "null", "{", "{}", new string('x', 32769),
            "{\"resource\":\"https://evil/mcp\"}", "{\"resource\":\"" + Resource + "\",\"session\":null}" })
            Assert.Equal(400, auth.Process(input).Status);
        Assert.Equal(403, auth.Process(Body(new string('A', 64), proof: "forged")).Status);
        Assert.Null(auth.ResolveSid("S-1-5-21-123"));
        using var disabled = new WindowsMcpAuthentication(Resource, () => false);
        Assert.Equal(403, disabled.Process(Body()).Status);
    }

    // Bounded exchanges expire revoke and cannot be reused after failure.
    [Fact]
    public void BoundedExchangesExpireRevokeAndCannotBeReusedAfterFailure()
    {
        var clock = new Clock();
        using var auth = new WindowsMcpAuthentication(Resource, () => true, clock);
        string id = Session(auth.Process(Body()));
        Assert.Equal(400, auth.Process(Body(id)).Status);
        Assert.Equal(403, auth.Process(Body(id)).Status);
        id = Session(auth.Process(Body()));
        clock.Now += TimeSpan.FromSeconds(31);
        Assert.Equal(403, auth.Process(Body(id, "blob")).Status);
        id = Session(auth.Process(Body()));
        auth.Revoke();
        Assert.Equal(403, auth.Process(Body(id, "blob")).Status);
        for (int i = 0; i < 64; i++) Assert.Equal(200, auth.Process(Body()).Status);
        Assert.Equal(429, auth.Process(Body()).Status);
        clock.Now += TimeSpan.FromSeconds(31);
        Assert.Equal(200, auth.Process(Body()).Status);
    }

    // Sessions remain provider scoped and pairing gated.
    [Fact]
    public void SessionsRemainProviderScopedAndPairingGated()
    {
        bool active = true;
        using var auth = new WindowsMcpAuthentication(Resource, () => active);
        using var other = new WindowsMcpAuthentication(Resource, () => true);
        using var current = WindowsIdentity.GetCurrent();
        string token = WindowsIdentity.RunImpersonated(current.AccessToken, () => {
            using var identity = WindowsIdentity.GetCurrent();
            return auth.Sessions.Issue(identity);
        });
        Assert.Equal(current.User!.Value, auth.ResolveSid(token));
        Assert.Null(other.ResolveSid(token));
        active = false;
        Assert.Null(auth.ResolveSid(token));
        active = true;
        auth.Revoke();
        Assert.Null(auth.ResolveSid(token));
    }

    // Existing paired o auth route needs no Windows listener configuration.
    [Fact]
    public async Task ExistingPairedOAuthRouteNeedsNoWindowsListenerConfiguration()
    {
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-mcp-exchange-" + Guid.NewGuid().ToString("N"));
        using var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        Guid owner = Guid.NewGuid();
        var runtime = new ChatRuntime(directory, new AgentEndpointOptions(), NullLogger<ChatRuntime>.Instance,
            "RokoRAG.Exchange.Test." + Guid.NewGuid().ToString("N"), "direct") { IsControllerActive = _ => true };
        var configuration = new ChatDeployment("native_single_user", "https://rag.example", port, IdentityMode: "native_single_user");
        JsonElement Value(IResult result) => JsonSerializer.SerializeToElement(((IValueHttpResult)result).Value,
            new JsonSerializerOptions(JsonSerializerDefaults.Web));
        int Status(IResult result) => ((IStatusCodeHttpResult)result).StatusCode!.Value;
        try
        {
            await runtime.Configure(owner, configuration, default);
            Assert.Null(configuration.WindowsAuthentication);
            Assert.Equal(401, Status(await runtime.OAuth(Guid.NewGuid(), new("windows", Body()), default)));
            var response = Value(await runtime.OAuth(owner, new("windows", Body()), default));
            Assert.Equal(200, response.GetProperty("status").GetInt32());
            string session = response.GetProperty("body").GetProperty("session").GetString()!;
            Assert.True(response.GetProperty("body").GetProperty("verifiedWindowsIdentity").GetBoolean());
            // Seed a verified Windows session to exercise the paired validation
            // contract without making this test depend on a domain controller.
            var windows = (WindowsMcpAuthentication)typeof(ChatRuntime).GetField("windowsMcp",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)!.GetValue(runtime)!;
            using var current = WindowsIdentity.GetCurrent();
            string token = WindowsIdentity.RunImpersonated(current.AccessToken, () => {
                using var identity = WindowsIdentity.GetCurrent();
                return windows.Sessions.Issue(identity);
            });
            var ordinary = Value(await runtime.Check(new(token), null, default));
            Assert.True(ordinary.GetProperty("active").GetBoolean());
            Assert.False(ordinary.TryGetProperty("windowsSid", out _));
            var identified = Value(await runtime.Check(new(token, IncludeWindowsIdentity: true), null, default));
            Assert.Equal(current.User!.Value, identified.GetProperty("windowsSid").GetString());
            Assert.Equal(401, Status(await runtime.Check(new("rrw1_invalid", IncludeWindowsIdentity: true), null, default)));
            await runtime.Revoke(owner, default);
            Assert.Equal(401, Status(await runtime.Check(new(token, IncludeWindowsIdentity: true), null, default)));
            response = Value(await runtime.OAuth(owner, new("windows", Body(session, "blob")), default));
            Assert.Equal(403, response.GetProperty("status").GetInt32());
            await runtime.Configure(owner, configuration with { Mode = "disabled" }, default);
            Assert.Equal(503, Status(await runtime.OAuth(owner, new("windows", Body()), default)));
        }
        finally
        {
            await runtime.StopAsync(default);
            using var connection = new Microsoft.Data.Sqlite.SqliteConnection("Data Source=" + Path.Combine(directory, "chat-tokens.db"));
            Microsoft.Data.Sqlite.SqliteConnection.ClearPool(connection);
            if (Directory.Exists(directory)) Directory.Delete(directory, true);
        }
    }
}
