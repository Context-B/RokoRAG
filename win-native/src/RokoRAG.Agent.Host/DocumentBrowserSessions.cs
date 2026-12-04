// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Management;
using Microsoft.AspNetCore.DataProtection;

namespace RokoRAG.Agent.Host;

/// <summary>Independent browser consent. Browser cookies are random references, never chat tokens.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class DocumentBrowserSessions(string directory, ChatRuntime runtime, Func<Guid, bool> isControllerActive,
    ChatRuntime? fallback = null, ChatRuntime? direct = null)
{
    public sealed record Command(string Operation, string Origin = "", string Session = "", string Code = "", string State = "", string Document = "");
    public sealed record Session(Guid Controller, string Origin, EnterpriseChatSettings Settings,
        DateTimeOffset Expires, string State, string Verifier, string Approval, string Sid = "",
        string Access = "", string Refresh = "", DateTimeOffset TokenExpires = default, bool Approved = false, string Document = "", string Provider = "", bool Diagnostics = false);
    private readonly SemaphoreSlim gate = new(1);
    private readonly Dictionary<string, Session> sessions = new();
    private bool loaded;
    private IDataProtector? protector;
    private IDataProtector Protector => protector ??= CreateProtector();
    private IDataProtector CreateProtector()
    {
        var certificate = new AgentCertificateStore(Path.Combine(directory, "document-browser-signing"), encryption: true).LoadOrCreate();
        return DataProtectionProvider.Create(new DirectoryInfo(Path.Combine(directory, "document-browser-keys")),
            builder => builder.ProtectKeysWithCertificate(certificate).UnprotectKeysWithAnyCertificate(certificate))
            .CreateProtector("RokoRAG.DocumentBrowserSessions.v2");
    }
    private string Store => Path.Combine(directory, "document-browser-sessions.v2");
    private static string Random() => Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
    private static string Hash(string value) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value)));
    private static string Base64(byte[] value) => Convert.ToBase64String(value).TrimEnd('=').Replace('+', '-').Replace('/', '_');
    private async Task<ChatRuntime> ActiveRuntime(CancellationToken ct, string? origin = null, string provider = "")
    {
        if (provider == "diagnostics-direct") return direct ?? throw new InvalidOperationException("Direct identity unavailable.");
        if (provider == "direct" && (direct is null || direct.PublicOrigin != origin))
            throw new InvalidOperationException("Direct browser origin changed.");
        if (direct is not null && origin is not null && direct.PublicOrigin == origin)
        { await direct.BrowserSettings(ct); return direct; }
        try { await runtime.BrowserSettings(ct); return runtime; }
        catch (InvalidOperationException) when (fallback is not null)
        {
            try { await fallback.BrowserSettings(ct); return fallback; }
            catch (InvalidOperationException) when (direct is not null)
            { await direct.BrowserSettings(ct); return direct; }
        }
    }
    private void Load()
    {
        if (loaded) return;
        if (File.Exists(Store))
        {
            var bytes = Protector.Unprotect(File.ReadAllBytes(Store));
            try { foreach (var row in JsonSerializer.Deserialize<Dictionary<string, Session>>(bytes)!) sessions[row.Key] = row.Value; }
            finally { CryptographicOperations.ZeroMemory(bytes); }
        }
        loaded = true;
    }
    private void Save()
    {
        byte[] bytes = JsonSerializer.SerializeToUtf8Bytes(sessions);
        try { File.WriteAllBytes(Store + ".tmp", Protector.Protect(bytes)); File.Move(Store + ".tmp", Store, true); }
        finally { CryptographicOperations.ZeroMemory(bytes); }
    }
    // Diagnostics authenticates on the Console origin, independently of citation links.
    private static string Callback(Session session) => session.Origin + (session.Diagnostics
        ? "/admin/index-diagnostics/callback" : "/documents/callback");
    private async Task<Session> Refresh(Session session, CancellationToken ct, string? code = null)
    {
        var settings = session.Settings;
        if (settings.Mode != "entra") return session;
        if (code is null && session.TokenExpires > DateTimeOffset.UtcNow.AddMinutes(1)) return session;
        using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { Timeout = TimeSpan.FromSeconds(15) };
        var broker = new WindowsCredentialBroker();
        await using var secret = await broker.AcquireAsync(EnterpriseChatIdentity.SecretKey(settings), ct);
        var fields = new Dictionary<string, string> {
            ["client_id"] = settings.ClientId, ["client_secret"] = Encoding.UTF8.GetString(secret.Secret.Span),
            ["scope"] = "api://" + settings.ClientId + "/rokorag.search offline_access",
            ["grant_type"] = code is null ? "refresh_token" : "authorization_code" };
        if (code is null) fields["refresh_token"] = session.Refresh;
        else { fields["code"] = code; fields["code_verifier"] = session.Verifier; fields["redirect_uri"] = Callback(session); }
        using var response = await http.PostAsync($"https://login.microsoftonline.com/{settings.TenantId}/oauth2/v2.0/token", new FormUrlEncodedContent(fields), ct);
        if (!response.IsSuccessStatusCode) throw new UnauthorizedAccessException();
        await using var stream = await response.Content.ReadAsStreamAsync(ct);
        byte[] buffer = new byte[65537]; int count = 0;
        while (count < buffer.Length) { int n = await stream.ReadAsync(buffer.AsMemory(count), ct); if (n == 0) break; count += n; }
        if (count == buffer.Length) throw new UnauthorizedAccessException();
        using var json = JsonDocument.Parse(buffer.AsMemory(0, count));
        var data = json.RootElement;
        string token = data.GetProperty("access_token").GetString()!;
        string? sid = await (await ActiveRuntime(ct, session.Origin, session.Provider)).ResolveBrowserSidAsync(token, ct);
        if (sid is null || (session.Sid.Length != 0 && sid != session.Sid)) throw new UnauthorizedAccessException();
        return session with { Access = token, Refresh = data.TryGetProperty("refresh_token", out var r) ? r.GetString()! : session.Refresh,
            TokenExpires = DateTimeOffset.UtcNow.AddSeconds(Math.Clamp(data.GetProperty("expires_in").GetInt32(), 1, 86400)), Sid = sid,
            Approved = true, State = "", Verifier = "", Expires = code is null ? session.Expires : DateTimeOffset.UtcNow.AddDays(7) };
    }
    public async Task<string?> ResolveSidAsync(string token, CancellationToken ct)
    {
        if (token.Length != 64 || !token.All(Uri.IsHexDigit)) return null;
        await gate.WaitAsync(ct);
        try
        {
            Load(); string key = Hash(token);
            if (!sessions.TryGetValue(key, out var session)) return null;
            var active = await ActiveRuntime(ct, session.Origin, session.Provider);
            if (!session.Approved || session.Expires <= DateTimeOffset.UtcNow ||
                !isControllerActive(session.Controller) || session.Settings != await active.BrowserSettings(ct)) return null;
            var updated = await Refresh(session, ct);
            if (updated != session) { sessions[key] = updated; Save(); }
            return updated.Settings.Mode == "entra" ? await active.ResolveBrowserSidAsync(updated.Access, ct) : updated.Sid;
        }
        catch (Exception error) when (error is UnauthorizedAccessException or HttpRequestException or JsonException or InvalidOperationException or CryptographicException or IOException)
        { return null; }
        finally { gate.Release(); }
    }
    public async Task<object> Execute(Guid controller, Command request, CancellationToken ct)
    {
        await gate.WaitAsync(ct);
        try
        {
            if (!isControllerActive(controller)) throw new UnauthorizedAccessException();
            Load();
            foreach (string key in sessions.Where(x => x.Value.Expires <= DateTimeOffset.UtcNow || !isControllerActive(x.Value.Controller)).Select(x => x.Key).ToArray()) sessions.Remove(key);
            if (request.Operation == "status") { var ready = await (await ActiveRuntime(ct)).BrowserSettings(ct); return new { supported = ready.Mode is "entra" or "native_single_user" }; }
            if (request.Operation == "revoke") { foreach (var key in sessions.Where(x => x.Value.Controller == controller).Select(x => x.Key).ToArray()) sessions.Remove(key); Save(); return new { revoked = true }; }
            if (request.Operation == "logout") { if (sessions.TryGetValue(Hash(request.Session), out var old) && old.Controller == controller) sessions.Remove(Hash(request.Session)); Save(); return new { loggedOut = true }; }
            var requestedSession = request.Operation == "approve" ? sessions.Values.FirstOrDefault(s => s.Controller == controller && s.Approval == request.Code) :
                sessions.GetValueOrDefault(Hash(request.Session));
            string? requestedOrigin = request.Operation is "begin" or "beginDiagnostics" ? request.Origin : requestedSession?.Origin;
            var active = await ActiveRuntime(ct, requestedOrigin, requestedSession?.Provider ?? "");
            var settings = await active.BrowserSettings(ct);
            if (request.Operation == "beginDiagnostics" && settings.Mode != "entra")
                throw new InvalidOperationException("Organizational document identity unavailable.");
            if (request.Operation is "begin" or "beginDiagnostics")
            {
                if ((request.Operation == "begin" && !Guid.TryParse(request.Document, out _)) || !Uri.TryCreate(request.Origin, UriKind.Absolute, out var origin) || origin.Scheme != "https" ||
                    origin.UserInfo.Length != 0 || origin.GetLeftPart(UriPartial.Authority) != request.Origin || settings.Mode is not ("entra" or "native_single_user")) throw new ArgumentException();
                if (sessions.Count >= 128) throw new InvalidOperationException("Browser session limit reached.");
                string token = Random(), state = Random(), verifier = Base64(RandomNumberGenerator.GetBytes(32));
                var session = new Session(controller, request.Origin, settings, DateTimeOffset.UtcNow.AddMinutes(5),
                    Hash(state), verifier, Convert.ToHexString(RandomNumberGenerator.GetBytes(16)), Document: request.Document, Diagnostics: request.Operation == "beginDiagnostics",
                    Provider: ReferenceEquals(active, direct) ? (request.Operation == "beginDiagnostics" ? "diagnostics-direct" : "direct") : "");
                sessions[Hash(token)] = session; Save();
                string? redirect = settings.Mode == "entra" ? $"https://login.microsoftonline.com/{settings.TenantId}/oauth2/v2.0/authorize?" +
                    string.Join("&", new Dictionary<string, string> { ["client_id"] = settings.ClientId, ["response_type"] = "code",
                        ["redirect_uri"] = Callback(session), ["scope"] = "api://" + settings.ClientId + "/rokorag.search offline_access",
                        ["state"] = state, ["code_challenge"] = Base64(SHA256.HashData(Encoding.ASCII.GetBytes(verifier))), ["code_challenge_method"] = "S256" }
                        .Select(x => Uri.EscapeDataString(x.Key) + "=" + Uri.EscapeDataString(x.Value))) : null;
                return new { session = token, approval = settings.Mode == "native_single_user" ? session.Approval : null, redirect };
            }
            if (request.Operation == "approve")
            {
                var entry = sessions.SingleOrDefault(x => x.Value.Controller == controller && x.Value.Approval == request.Code && !x.Value.Approved);
                if (entry.Key is null || entry.Value.Settings != settings || settings.Mode != "native_single_user") throw new UnauthorizedAccessException();
                string sid = active.ApproveBrowserOwner() ?? throw new UnauthorizedAccessException();
                sessions[entry.Key] = entry.Value with { Sid = sid, Approved = true, Approval = "", State = "", Verifier = "", Expires = DateTimeOffset.UtcNow.AddDays(7) }; Save();
                return new { approved = true };
            }
            string hash = Hash(request.Session);
            if (!sessions.TryGetValue(hash, out var current) || current.Controller != controller || current.Settings != settings) throw new UnauthorizedAccessException();
            if (request.Operation == "callback")
            {
                if (current.Approved || current.Settings.Mode != "entra" || current.State != Hash(request.State) || request.Code.Length is 0 or > 16384) throw new UnauthorizedAccessException();
                sessions.Remove(hash); Save(); // One attempt per authorization transaction.
                var refreshed = await Refresh(current, ct, request.Code);
                sessions[hash] = refreshed; Save();
                return new { approved = true, document = current.Document };
            }
            if (request.Operation == "validateDiagnostics")
            {
                if (!current.Approved || !current.Diagnostics || current.Settings.Mode != "entra") throw new UnauthorizedAccessException();
                var refreshed = await Refresh(current, ct);
                if (refreshed != current) { sessions[hash] = refreshed; Save(); }
                return new { active = true };
            }
            if (request.Operation == "poll") return new { approved = current.Approved, approval = current.Approval, document = current.Document };
            throw new ArgumentException();
        }
        finally { gate.Release(); }
    }
    public static void Map(WebApplication app)
    {
        app.MapPost("/controller/v1/storage-sources/documents/browser", async (Command request, HttpContext context, DocumentBrowserSessions sessions) => {
            if (!context.Request.IsHttps || context.Items[typeof(NativeTrustAuthority.Peer)] is not NativeTrustAuthority.Peer { Role: "application" } peer) return Results.Unauthorized();
            context.Response.Headers.CacheControl = "no-store";
            try { return Results.Ok(await sessions.Execute(peer.ControllerId, request, context.RequestAborted)); }
            catch (UnauthorizedAccessException) { return Results.Unauthorized(); }
            catch (ArgumentException) { return Results.BadRequest(); }
            catch (Exception error) when (error is InvalidOperationException or IOException or CryptographicException or HttpRequestException or JsonException)
            { return Results.StatusCode(503); }
        }).RequireRateLimiting("chat");
    }
}
