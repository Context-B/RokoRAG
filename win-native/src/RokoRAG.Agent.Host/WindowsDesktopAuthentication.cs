// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Net;
using System.Net.Security;
using System.Security.Authentication.ExtendedProtection;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Security.Cryptography;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.AspNetCore.Connections.Features;
using Microsoft.AspNetCore.Server.Kestrel.Core;
using Microsoft.AspNetCore.RateLimiting;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.FileAuthz;

namespace RokoRAG.Agent.Host;

public sealed record WindowsDesktopOptions(string PublicUrl, string BindAddress, int Port,
    string CertificatePath, string PrivateKeyPath);

/// <summary>Native TLS endpoint exchanging verified Windows credentials for MCP bearer sessions.
/// It must be reached directly or by TCP passthrough, never by an HTTP reverse proxy.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class WindowsDesktopAuthentication : IAsyncDisposable
{
    private readonly WebApplication app;
    private readonly X509Certificate2 certificate;
    private readonly X509Certificate2Collection certificateChain = new();
    private readonly WindowsFileAuthorizationService authorization;
    private readonly Func<bool> active;
    public WindowsDesktopSessions Sessions { get; }
    public static void Validate(WindowsDesktopOptions options)
    {
        if (!Uri.TryCreate(options.PublicUrl, UriKind.Absolute, out var uri) || uri.Scheme != "https" ||
            uri.UserInfo.Length != 0 || uri.Query.Length != 0 || uri.Fragment.Length != 0 ||
            uri.AbsolutePath != "/auth/windows/token" || options.Port is < 1024 or > 65535 ||
            !IPAddress.TryParse(options.BindAddress, out _) ||
            !Path.IsPathFullyQualified(options.CertificatePath) || !Path.IsPathFullyQualified(options.PrivateKeyPath))
            throw new ArgumentException("Invalid Windows authentication endpoint configuration.");
    }
    public WindowsDesktopAuthentication(WindowsDesktopOptions options, string resource, Func<bool> active)
    {
        Validate(options);
        this.active = active;
        using var pem = X509Certificate2.CreateFromPemFile(options.CertificatePath, options.PrivateKeyPath);
        byte[] exported = pem.Export(X509ContentType.Pkcs12);
        try { certificate = X509CertificateLoader.LoadPkcs12(exported, null); }
        finally { CryptographicOperations.ZeroMemory(exported); }
        try
        {
            var builder = WebApplication.CreateBuilder(new WebApplicationOptions { Args = [] });
            builder.Logging.ClearProviders(); // No request bodies, Authorization headers or bearer responses in logs.
            builder.WebHost.ConfigureKestrel(k =>
            {
                k.Limits.MaxConcurrentConnections = 64;
                k.Limits.MaxRequestBodySize = 4096;
                k.Limits.MaxRequestHeadersTotalSize = 65536;
                k.Limits.KeepAliveTimeout = TimeSpan.FromSeconds(15);
                k.Limits.RequestHeadersTimeout = TimeSpan.FromSeconds(10);
                k.Listen(IPAddress.Parse(options.BindAddress), options.Port, listen =>
                {
                    listen.Protocols = HttpProtocols.Http1;
                    listen.UseHttps(https =>
                    {
                        https.ServerCertificate = certificate;
                        certificateChain.ImportFromPem(File.ReadAllText(options.CertificatePath));
                        https.ServerCertificateChain = certificateChain;
                    });
                    listen.Use(next => async connection =>
                    {
                        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
                        using var abort = timeout.Token.Register(() => connection.Abort());
                        // Obtain the real TLS channel binding, not a caller-provided certificate hash.
                        var tls = connection.Features.Get<Microsoft.AspNetCore.Server.Kestrel.Core.Features.ISslStreamFeature>();
                        using var binding = tls?.SslStream.TransportContext?.GetChannelBinding(ChannelBindingKind.Endpoint);
                        if (binding is null) { connection.Abort(); return; }
                        using var state = new Exchange(binding);
                        connection.Items[typeof(Exchange)] = state;
                        await next(connection);
                    });
                });
            });
            builder.Services.AddRateLimiter(o =>
            {
                o.RejectionStatusCode = 429;
                o.AddFixedWindowLimiter("windows", l => { l.PermitLimit = 240; l.Window = TimeSpan.FromMinutes(1); l.QueueLimit = 0; });
            });
            app = builder.Build();
            authorization = new(NullLogger<WindowsFileAuthorizationService>.Instance);
            Sessions = new();
            app.UseRateLimiter();
            app.MapPost("/auth/windows/token", async (HttpContext http) =>
            {
                http.Response.Headers.CacheControl = "no-store";
                if (!Uri.TryCreate("https://" + http.Request.Host.Value + "/", UriKind.Absolute, out var requestOrigin) ||
                    !string.Equals(requestOrigin.Authority, new Uri(options.PublicUrl).Authority, StringComparison.OrdinalIgnoreCase))
                { http.Response.StatusCode = 400; return; }
                if (!active()) { http.Response.StatusCode = 403; return; }
                var state = (Exchange)http.Features.Get<IConnectionItemsFeature>()!.Items[typeof(Exchange)]!;
                if (state.Issued || ++state.Rounds > 7 || DateTime.UtcNow - state.Start > TimeSpan.FromSeconds(30))
                { http.Response.StatusCode = 403; http.Response.Headers.Connection = "close"; return; }
                var input = await http.Request.ReadFromJsonAsync<TokenRequest>(http.RequestAborted);
                if (input?.Resource != resource) { http.Response.StatusCode = 400; return; }
                if (state.Completed)
                {
                    // A final SSPI MIC binds issuance even when Windows optimizes local
                    // NTLM and does not reject a bad CBT during the handshake itself.
                    state.Issued = true;
                    http.Response.Headers.Connection = "close";
                    byte[] proof;
                    try { proof = Convert.FromBase64String(http.Request.Headers["X-RokoRAG-Windows-Proof"].ToString()); }
                    catch (FormatException) { http.Response.StatusCode = 403; return; }
                    byte[] message = Encoding.UTF8.GetBytes("RokoRAG Windows session v1\n" + resource + "\n" + state.Nonce + "\n" + state.Binding);
                    try
                    {
                        if (proof.Length == 0 || !state.Authentication.VerifyIntegrityCheck(message, proof) || !active() ||
                            state.Authentication.RemoteIdentity is not WindowsIdentity verified)
                        { http.Response.StatusCode = 403; return; }
                        string token = Sessions.Issue(verified);
                        await http.Response.WriteAsJsonAsync(new
                        {
                            access_token = token,
                            token_type = "Bearer",
                            expires_in = WindowsDesktopSessions.LifetimeSeconds
                        });
                    }
                    catch (Exception error) when (error is UnauthorizedAccessException or System.ComponentModel.Win32Exception)
                    { http.Response.StatusCode = 403; }
                    catch (InvalidOperationException) { http.Response.StatusCode = 429; }
                    return;
                }
                string header = http.Request.Headers.Authorization.ToString();
                if (header.Length == 0 && state.Rounds == 1)
                { http.Response.StatusCode = 401; http.Response.Headers.WWWAuthenticate = "Negotiate"; return; }
                if (!header.StartsWith("Negotiate ", StringComparison.OrdinalIgnoreCase))
                { http.Response.StatusCode = 400; http.Response.Headers.Connection = "close"; return; }
                string? output;
                NegotiateAuthenticationStatusCode status;
                try { output = state.Authentication.GetOutgoingBlob(header[10..], out status); }
                catch (FormatException) { http.Response.StatusCode = 400; http.Response.Headers.Connection = "close"; return; }
                if (!string.IsNullOrEmpty(output)) http.Response.Headers.WWWAuthenticate = "Negotiate " + output;
                if (status == NegotiateAuthenticationStatusCode.ContinueNeeded) { http.Response.StatusCode = 401; return; }
                if (status != NegotiateAuthenticationStatusCode.Completed ||
                    state.Authentication.RemoteIdentity is not WindowsIdentity identity || !active())
                { http.Response.StatusCode = 403; http.Response.Headers.Connection = "close"; return; }
                state.Completed = true;
                http.Response.StatusCode = 202;
                await http.Response.WriteAsJsonAsync(new { proof_nonce = state.Nonce });
            }).RequireRateLimiting("windows");
        }
        catch
        {
            Sessions?.Dispose();
            authorization?.Dispose();
            certificate.Dispose();
            foreach (var item in certificateChain) item.Dispose();
            throw;
        }
    }
    public Task StartAsync(CancellationToken ct) => app.StartAsync(ct);
    public string? ResolveSid(string token)
    {
        if (!active()) return null;
        using var identity = Sessions.Acquire(token);
        return identity?.User?.Value;
    }
    public async Task<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(string token,
        IReadOnlyList<FileAuthorizationRequest> files, CancellationToken ct)
    {
        if (!active()) throw new UnauthorizedAccessException();
        using var identity = Sessions.Acquire(token) ?? throw new UnauthorizedAccessException();
        var result = await authorization.AuthorizeAsync(identity.AccessToken, files, ct);
        if (ResolveSid(token) != identity.User?.Value) throw new UnauthorizedAccessException();
        return result;
    }
    public async ValueTask DisposeAsync()
    {
        Sessions.Dispose();
        try { try { await app.StopAsync(); } finally { await app.DisposeAsync(); } }
        finally { certificate.Dispose(); foreach (var item in certificateChain) item.Dispose(); authorization.Dispose(); }
    }
    private sealed record TokenRequest(string Resource);
    private sealed class Exchange(ChannelBinding binding) : IDisposable
    {
        public int Rounds;
        public bool Issued;
        public bool Completed;
        public string Nonce { get; } = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
        public string Binding { get; } = SerializeBinding(binding);
        public DateTime Start { get; } = DateTime.UtcNow;
        public NegotiateAuthentication Authentication { get; } = new(new NegotiateAuthenticationServerOptions
        {
            Package = "Negotiate",
            Credential = CredentialCache.DefaultNetworkCredentials,
            Binding = binding,
            Policy = new ExtendedProtectionPolicy(PolicyEnforcement.Always),
            RequiredProtectionLevel = ProtectionLevel.Sign,
            RequiredImpersonationLevel = TokenImpersonationLevel.Impersonation
        });
        public void Dispose() => Authentication.Dispose();
        private static string SerializeBinding(ChannelBinding value)
        {
            byte[] bytes = new byte[value.Size];
            Marshal.Copy(value.DangerousGetHandle(), bytes, 0, bytes.Length);
            return Convert.ToBase64String(bytes);
        }
    }
}
