// Diagnostic HTTPS receiver for the Claude Desktop proxy identity experiment.
// This is isolated test tooling, not a production authentication endpoint.
using System.Net;
using System.Net.Security;
using System.Security.Authentication;
using System.Security.Principal;
using System.Security.Cryptography.X509Certificates;
using Microsoft.AspNetCore.Connections.Features;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using RokoRAG.Agent.FileAuthz;

var builder = WebApplication.CreateBuilder(args);
if (builder.Configuration["mode"] == "token")
{
    await WindowsTokenLab.RunAsync(builder);
    return;
}
string Required(string key) => builder.Configuration[key] ?? throw new ArgumentException($"Missing --{key}");
using var pemCertificate = X509Certificate2.CreateFromPemFile(Required("certificate"), Required("key"));
// Schannel requires a persisted provider key; the default import removes its
// temporary key container when the certificate is disposed.
using var certificate = X509CertificateLoader.LoadPkcs12(pemCertificate.Export(X509ContentType.Pkcs12), null);
string fixtures = Path.GetFullPath(Required("fixtures"));
int port = int.Parse(builder.Configuration["port"] ?? "17443");
builder.WebHost.ConfigureKestrel(options =>
{
    options.Limits.MaxConcurrentConnections = 32;
    options.Limits.KeepAliveTimeout = TimeSpan.FromSeconds(30);
    options.Limits.RequestHeadersTimeout = TimeSpan.FromSeconds(10);
    options.Listen(IPAddress.Parse(builder.Configuration["bind"] ?? "127.0.0.1"), port, listen =>
    {
        listen.Protocols = HttpProtocols.Http1;
        listen.UseHttps(certificate);
        listen.Use(next => async connection =>
        {
            using var state = new AuthenticationState();
            connection.Items[typeof(AuthenticationState)] = state;
            await next(connection);
        });
    });
});
builder.Services.AddSingleton<WindowsFileAuthorizationService>();
var app = builder.Build();
app.MapGet("/identity", async (HttpContext http, WindowsFileAuthorizationService fileAuthz) =>
{
    var state = (AuthenticationState)http.Features.Get<IConnectionItemsFeature>()!.Items[typeof(AuthenticationState)]!;
    http.Response.Headers.CacheControl = "no-store";
    if (!state.Authentication.IsAuthenticated)
    {
        string authorization = http.Request.Headers.Authorization.ToString();
        if (authorization.Length == 0)
        {
            http.Response.Headers.WWWAuthenticate = "Negotiate";
            http.Response.StatusCode = 401;
            return;
        }
        if (++state.Rounds > 5 || DateTime.UtcNow - state.Start > TimeSpan.FromSeconds(30) ||
            !authorization.StartsWith("Negotiate ", StringComparison.OrdinalIgnoreCase))
        { http.Response.StatusCode = 403; http.Response.Headers.Connection = "close"; return; }
        string? output;
        NegotiateAuthenticationStatusCode status;
        try { output = state.Authentication.GetOutgoingBlob(authorization[10..], out status); }
        catch (FormatException) { http.Response.StatusCode = 400; http.Response.Headers.Connection = "close"; return; }
        if (!string.IsNullOrEmpty(output)) http.Response.Headers.WWWAuthenticate = "Negotiate " + output;
        if (status == NegotiateAuthenticationStatusCode.ContinueNeeded) { http.Response.StatusCode = 401; return; }
        if (status != NegotiateAuthenticationStatusCode.Completed)
        {
            // Status only: authentication blobs must never enter diagnostic logs.
            app.Logger.LogWarning("Negotiate failed: {Status}", status);
            http.Response.StatusCode = 403; http.Response.Headers.Connection = "close"; return;
        }
    }
    if (state.Authentication.RemoteIdentity is not WindowsIdentity identity || identity.User is null ||
        identity.IsAnonymous || identity.IsGuest || identity.IsSystem)
    { http.Response.StatusCode = 403; return; }
    string sid = identity.User.Value;
    var checks = new List<object>();
    foreach (string name in new[] { "allow.txt", "deny.txt" })
    {
        string path = Path.Combine(fixtures, name);
        string decision;
        try { decision = (await fileAuthz.AuthorizeAsync(sid, [new(path, "read")], http.RequestAborted))[0].Result.ToString(); }
        catch (Exception error) { decision = "Error:" + error.GetType().Name; }
        string actual = WindowsIdentity.RunImpersonated(identity.AccessToken, () =>
        {
            try { using var file = File.OpenRead(path); return "Allow"; }
            catch (UnauthorizedAccessException) { return "Deny"; }
            catch (Exception error) { return "Error:" + error.GetType().Name; }
        });
        checks.Add(new { file = name, nativeDecision = decision, tokenDecision = actual, matches = decision == actual });
    }
    await http.Response.WriteAsJsonAsync(new { account = identity.Name, sid, protocol = state.Authentication.Package,
        impersonationLevel = identity.ImpersonationLevel.ToString(), connection = http.Connection.Id, checks });
});
await app.RunAsync();

sealed class AuthenticationState : IDisposable
{
    public DateTime Start { get; } = DateTime.UtcNow;
    public int Rounds { get; set; }
    public NegotiateAuthentication Authentication { get; } = new(new NegotiateAuthenticationServerOptions
    {
        Package = "Negotiate", Credential = CredentialCache.DefaultNetworkCredentials,
        RequiredProtectionLevel = ProtectionLevel.None,
        RequiredImpersonationLevel = TokenImpersonationLevel.Impersonation
    });
    public void Dispose() => Authentication.Dispose();
}
