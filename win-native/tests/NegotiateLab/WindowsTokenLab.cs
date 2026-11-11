// Exercises the production Native Windows endpoint and token ACL service without
// installing/reconfiguring the Native service or changing the live MCP deployment.
using System.Security.Cryptography.X509Certificates;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using RokoRAG.Agent.Host;

static class WindowsTokenLab
{
    public static async Task RunAsync(WebApplicationBuilder builder)
    {
        string Required(string key) => builder.Configuration[key] ?? throw new ArgumentException(key);
        string fixtures = Path.GetFullPath(Required("fixtures"));
        string resource = "https://localhost:17444/mcp";
        using var mcpAuthentication = new WindowsMcpAuthentication(resource, () => true);
        // A separate loopback HTTP hop deliberately removes TLS and connection
        // affinity, as the real MCP -> application -> paired Native route does.
        var relayBuilder = WebApplication.CreateBuilder();
        relayBuilder.Logging.ClearProviders();
        relayBuilder.WebHost.ConfigureKestrel(k => k.ListenLocalhost(17445));
        await using var relay = relayBuilder.Build();
        relay.MapPost("/exchange", async (HttpContext context) => {
            using var reader = new StreamReader(context.Request.Body);
            var result = mcpAuthentication.Process(await reader.ReadToEndAsync());
            return Results.Json(result.Body, statusCode: result.Status);
        });
        await relay.StartAsync();
        await using var authentication = new WindowsDesktopAuthentication(
            new("https://localhost:17443/auth/windows/token", "127.0.0.1", 17443,
                Path.GetFullPath(Required("certificate")), Path.GetFullPath(Required("key"))), resource, () => true);
        using var pem = X509Certificate2.CreateFromPemFile(Required("certificate"), Required("key"));
        using var certificate = X509CertificateLoader.LoadPkcs12(pem.Export(X509ContentType.Pkcs12), null);
        builder.WebHost.ConfigureKestrel(k => k.ListenLocalhost(17444, listen =>
        { listen.Protocols = HttpProtocols.Http1; listen.UseHttps(certificate); }));
        var app = builder.Build();
        app.MapPost("/oauth/windows", async (HttpContext context) => {
            using var client = new HttpClient(new SocketsHttpHandler { UseProxy = false });
            using var reader = new StreamReader(context.Request.Body);
            using var response = await client.PostAsync("http://localhost:17445/exchange",
                new StringContent(await reader.ReadToEndAsync(), System.Text.Encoding.UTF8, "application/json"));
            return Results.Content(await response.Content.ReadAsStringAsync(), "application/json", statusCode: (int)response.StatusCode);
        });
        app.MapPost("/mcp", async (HttpContext http) =>
        {
            string header = http.Request.Headers.Authorization.ToString();
            string token = header.StartsWith("Bearer ", StringComparison.Ordinal) ? header[7..] : "";
            bool mcp = mcpAuthentication.ResolveSid(token) is not null;
            if (!mcp && authentication.ResolveSid(token) is null) return Results.Unauthorized();
            RokoRAG.Agent.FileAuthz.FileAuthorizationRequest[] files =
                [new(Path.Combine(fixtures, "allow.txt"), "read"), new(Path.Combine(fixtures, "deny.txt"), "read")];
            var decisions = mcp ? await mcpAuthentication.AuthorizeAsync(token, files, http.RequestAborted) :
                await authentication.AuthorizeAsync(token, files, http.RequestAborted);
            return Results.Ok(new { sid = mcp ? mcpAuthentication.ResolveSid(token) : authentication.ResolveSid(token),
                decisions = decisions.Select(d => d.Result.ToString()).ToArray() });
        });
        await authentication.StartAsync(CancellationToken.None);
        await app.RunAsync();
    }
}
