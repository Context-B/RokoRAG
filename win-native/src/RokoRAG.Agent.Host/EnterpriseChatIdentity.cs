// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net.Http.Headers;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json;
using Microsoft.IdentityModel.JsonWebTokens;
using Microsoft.IdentityModel.Tokens;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Host;

public sealed record EnterpriseChatSettings(string Mode = "native_single_user", string TenantId = "",
    string ClientId = "", string OktaOrigin = "", string OktaClientId = "", string SidAttribute = "adSid",
    string ManagedClientId = "", string OktaKeyId = "", int SidCacheMinutes = 30);
public sealed record EnterpriseChatConfiguration(EnterpriseChatSettings Settings, string Secret = "", string ManagedSecret = "");

/// <summary>Provider tokens and Windows SIDs terminate here, inside Native.</summary>
public sealed class EnterpriseChatIdentity : IDisposable
{
    public const string JwtGrant = "urn:ietf:params:oauth:grant-type:jwt-bearer";
    private readonly EnterpriseChatSettings settings;
    private readonly HttpClient http;
    private readonly ICredentialBroker credentials;
    private readonly TimeProvider clock;
    private readonly ChatSidCache cache;
    private readonly X509Certificate2 signing;
    private readonly string issuer;
    private readonly string resource;
    private readonly string generation;
    private readonly SemaphoreSlim keysGate = new(1);
    private JsonWebKeySet? keys;
    private DateTimeOffset keysUntil;
    private readonly object replayGate = new();
    private readonly Dictionary<string, DateTimeOffset> replay = new();
    private readonly string? replayDatabase;
    public bool Enabled => settings.Mode != "native_single_user";
    public EnterpriseChatSettings Settings => settings;
    private string Authority => settings.Mode == "entra" ? $"https://login.microsoftonline.com/{settings.TenantId}" : settings.OktaOrigin;
    public static CredentialRequest SecretKey(EnterpriseChatSettings settings, bool managed = false) => new(
        new Guid(SHA256.HashData(Encoding.UTF8.GetBytes(JsonSerializer.Serialize(settings))).AsSpan(0, 16)),
        CredentialPurpose.EnterpriseDirectory, managed ? "chat-managed-client" : "chat-directory");

    public static void ValidateSettings(EnterpriseChatSettings value)
    {
        if (value.Mode is not ("native_single_user" or "entra" or "okta") || value.SidCacheMinutes is < 1 or > 1440)
            throw new ArgumentException("Invalid enterprise settings.");
        if (value.Mode == "entra" && (!Guid.TryParse(value.TenantId, out _) || !Guid.TryParse(value.ClientId, out _)))
            throw new ArgumentException("Entra tenant and API application UUIDs required.");
        if (value.Mode == "okta" && (!Uri.TryCreate(value.OktaOrigin, UriKind.Absolute, out var uri) ||
            uri.Scheme != "https" || uri.IsLoopback || uri.AbsolutePath != "/" || uri.Query.Length != 0 || uri.Fragment.Length != 0 || uri.UserInfo.Length != 0 ||
            value.OktaOrigin != uri.GetLeftPart(UriPartial.Authority) ||
            new[] { value.OktaClientId, value.ManagedClientId, value.OktaKeyId }.Any(string.IsNullOrWhiteSpace) ||
            !System.Text.RegularExpressions.Regex.IsMatch(value.SidAttribute, "^[a-zA-Z][a-zA-Z0-9_]{0,63}$")))
            throw new ArgumentException("Okta origin, service client, signing key ID, managed client and SID attribute required.");
    }

    public EnterpriseChatIdentity(EnterpriseChatSettings settings, ICredentialBroker credentials,
        X509Certificate2 signing, string issuer, string resource, HttpClient? client = null, TimeProvider? clock = null, string? replayDatabase = null, string generation = "test")
    {
        ValidateSettings(settings);
        this.settings = settings; this.credentials = credentials; this.signing = signing;
        this.issuer = issuer; this.resource = resource; this.clock = clock ?? TimeProvider.System;
        this.replayDatabase = replayDatabase;
        this.generation = generation;
        http = client ?? new HttpClient(new HttpClientHandler { AllowAutoRedirect = false }) { Timeout = TimeSpan.FromSeconds(10) };
        // Cache identity resolution independently of per-request credential and file authorization.
        cache = new(this.clock, TimeSpan.FromMinutes(settings.SidCacheMinutes));
    }

    public object Metadata() => settings.Mode == "entra" ? new
    {
        issuer = Authority + "/v2.0", authorization_endpoint = Authority + "/oauth2/v2.0/authorize",
        token_endpoint = Authority + "/oauth2/v2.0/token", scopes_supported = new[] { "api://" + settings.ClientId + "/rokorag.search", "offline_access" },
        grant_types_supported = new[] { "authorization_code", "refresh_token" }, response_types_supported = new[] { "code" },
        code_challenge_methods_supported = new[] { "S256" }
    } : (object)new
    {
        issuer, token_endpoint = issuer.TrimEnd('/') + "/oauth/token",
        grant_types_supported = new[] { JwtGrant }, scopes_supported = new[] { "rokorag.search" },
        token_endpoint_auth_methods_supported = new[] { "client_secret_post" },
        authorization_grant_profiles_supported = new[] { "urn:ietf:params:oauth:grant-profile:id-jag" }
    };

    private async Task<JsonElement> Send(HttpRequestMessage request, CancellationToken ct)
    {
        using (request)
        {
            using var response = await SendWithRetry(request, ct);
            response.EnsureSuccessStatusCode();
            using var stream = await response.Content.ReadAsStreamAsync(ct);
            byte[] buffer = new byte[262145]; int count = 0;
            while (count < buffer.Length)
            {
                int read = await stream.ReadAsync(buffer.AsMemory(count), ct);
                if (read == 0) break;
                count += read;
            }
            if (count == buffer.Length) throw new UnauthorizedAccessException("Provider response too large.");
            using var json = JsonDocument.Parse(buffer.AsMemory(0, count));
            return json.RootElement.Clone();
        }
    }

    private async Task<HttpResponseMessage> SendWithRetry(HttpRequestMessage request, CancellationToken ct)
    {
        var response = await http.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct);
        if (request.Method != HttpMethod.Get || (response.StatusCode != System.Net.HttpStatusCode.TooManyRequests &&
            response.StatusCode != System.Net.HttpStatusCode.ServiceUnavailable)) return response;
        var delay = response.Headers.RetryAfter?.Delta ??
            (response.Headers.RetryAfter?.Date - clock.GetUtcNow()) ?? TimeSpan.FromMilliseconds(250);
        if (delay > TimeSpan.FromSeconds(1)) return response; // Do not retry before the provider permits it.
        response.Dispose();
        await Task.Delay(delay < TimeSpan.Zero ? TimeSpan.Zero : delay, ct);
        using var retry = new HttpRequestMessage(request.Method, request.RequestUri);
        foreach (var header in request.Headers) retry.Headers.TryAddWithoutValidation(header.Key, header.Value);
        return await http.SendAsync(retry, HttpCompletionOption.ResponseHeadersRead, ct);
    }

    private async Task<IEnumerable<SecurityKey>> Keys(bool force, CancellationToken ct)
    {
        await keysGate.WaitAsync(ct);
        try
        {
            if (force || keys is null || keysUntil <= clock.GetUtcNow())
            {
                string url = settings.Mode == "entra" ? Authority + "/discovery/v2.0/keys" : Authority + "/oauth2/v1/keys";
                keys = new JsonWebKeySet((await Send(new(HttpMethod.Get, url), ct)).GetRawText());
                keysUntil = clock.GetUtcNow().AddMinutes(5);
            }
            return keys.GetSigningKeys();
        }
        finally { keysGate.Release(); }
    }

    private async Task<JsonWebToken> Validate(string token, string expectedIssuer, string audience, bool local, string? type, CancellationToken ct)
    {
        if (string.IsNullOrWhiteSpace(token) || token.Length > 16384) throw new UnauthorizedAccessException();
        var parameters = new TokenValidationParameters
        {
            ValidIssuer = expectedIssuer, ValidAudience = audience, ValidateIssuer = true, ValidateAudience = true,
            RequireSignedTokens = true, ValidateIssuerSigningKey = true, RequireExpirationTime = true,
            ValidAlgorithms = [SecurityAlgorithms.RsaSha256], ValidTypes = type is null ? null : [type],
            IssuerSigningKeys = local ? [new X509SecurityKey(signing)] : await Keys(false, ct),
            ValidateLifetime = true, ClockSkew = TimeSpan.Zero,
            LifetimeValidator = (nbf, exp, _, _) => exp > clock.GetUtcNow().UtcDateTime && (nbf is null || nbf <= clock.GetUtcNow().UtcDateTime)
        };
        var handler = new JsonWebTokenHandler { MapInboundClaims = false };
        var result = await handler.ValidateTokenAsync(token, parameters);
        if (!result.IsValid && !local && result.Exception is SecurityTokenSignatureKeyNotFoundException)
        {
            parameters.IssuerSigningKeys = await Keys(true, ct);
            result = await handler.ValidateTokenAsync(token, parameters);
        }
        if (!result.IsValid) throw new UnauthorizedAccessException("Invalid identity credential.");
        return (JsonWebToken)result.SecurityToken;
    }

    private static string Claim(JsonWebToken token, string name) => token.TryGetClaim(name, out var claim) ? claim.Value : "";
    private static bool Scope(string value) => value.Split(' ', StringSplitOptions.RemoveEmptyEntries).Contains("rokorag.search", StringComparer.Ordinal);

    public async Task<string> Resolve(string token, CancellationToken ct, Func<JsonWebToken, bool>? acceptClient = null)
    {
        using var budget = CancellationTokenSource.CreateLinkedTokenSource(ct);
        budget.CancelAfter(TimeSpan.FromSeconds(8)); ct = budget.Token;
        bool entra = settings.Mode == "entra";
        if (!Enabled) throw new UnauthorizedAccessException();
        var jwt = await Validate(token, entra ? Authority + "/v2.0" : issuer, entra ? settings.ClientId : resource, !entra, entra ? null : "at+jwt", ct);
        if (acceptClient is not null && !acceptClient(jwt)) throw new UnauthorizedAccessException("Client is not approved.");
        string user = Claim(jwt, entra ? "oid" : "sub");
        if (!Scope(Claim(jwt, entra ? "scp" : "scope")) || string.IsNullOrWhiteSpace(user) ||
            (entra && (Claim(jwt, "tid") != settings.TenantId || !Guid.TryParse(user, out _))) ||
            (!entra && Claim(jwt, "generation") != generation)) throw new UnauthorizedAccessException();
        return await cache.Resolve(settings.Mode + "|" + Authority + "|" + user,
            cancellation => entra ? EntraSid(token, user, cancellation) : OktaSid(user, cancellation), ct);
    }

    private async Task<string> EntraSid(string assertion, string user, CancellationToken ct)
    {
        await using var lease = await credentials.AcquireAsync(SecretKey(settings), ct);
        var token = await Send(new(HttpMethod.Post, Authority + "/oauth2/v2.0/token") { Content = new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["client_id"] = settings.ClientId, ["client_secret"] = Encoding.UTF8.GetString(lease.Secret.Span),
            ["grant_type"] = JwtGrant, ["requested_token_use"] = "on_behalf_of", ["assertion"] = assertion,
            ["scope"] = "https://graph.microsoft.com/User.Read"
        }) }, ct);
        const string graphOrigin = "https://graph.microsoft.com";
        var request = new HttpRequestMessage(HttpMethod.Get, graphOrigin + "/v1.0/me?$select=id,onPremisesSecurityIdentifier");
        request.Headers.Authorization = new("Bearer", token.GetProperty("access_token").GetString());
        var profile = await Send(request, ct);
        if (profile.GetProperty("id").GetString() != user) throw new UnauthorizedAccessException();
        return profile.GetProperty("onPremisesSecurityIdentifier").GetString() ?? "";
    }

    private async Task<string> OktaSid(string user, CancellationToken ct)
    {
        await using var lease = await credentials.AcquireAsync(SecretKey(settings), ct);
        using var rsa = RSA.Create(); rsa.ImportFromPem(Encoding.UTF8.GetString(lease.Secret.Span));
        string endpoint = Authority + "/oauth2/v1/token";
        var assertion = new JsonWebTokenHandler().CreateToken(new SecurityTokenDescriptor
        {
            Issuer = settings.OktaClientId, Audience = endpoint,
            Claims = new Dictionary<string, object> { ["sub"] = settings.OktaClientId, ["jti"] = Guid.NewGuid().ToString("N") },
            IssuedAt = clock.GetUtcNow().UtcDateTime, NotBefore = clock.GetUtcNow().UtcDateTime, Expires = clock.GetUtcNow().AddMinutes(1).UtcDateTime,
            SigningCredentials = new(new RsaSecurityKey(rsa) { KeyId = settings.OktaKeyId }, SecurityAlgorithms.RsaSha256)
        });
        var token = await Send(new(HttpMethod.Post, endpoint) { Content = new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["client_id"] = settings.OktaClientId, ["grant_type"] = "client_credentials", ["scope"] = "okta.users.read",
            ["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer", ["client_assertion"] = assertion
        }) }, ct);
        if (!System.Text.RegularExpressions.Regex.IsMatch(user, "^00u[a-zA-Z0-9]{1,125}$")) throw new UnauthorizedAccessException();
        var request = new HttpRequestMessage(HttpMethod.Get, Authority + "/api/v1/users/" + Uri.EscapeDataString(user));
        request.Headers.Authorization = new("Bearer", token.GetProperty("access_token").GetString());
        var profile = await Send(request, ct);
        if (profile.GetProperty("id").GetString() != user || profile.GetProperty("status").GetString() != "ACTIVE") throw new UnauthorizedAccessException();
        return profile.GetProperty("profile").GetProperty(settings.SidAttribute).GetString() ?? "";
    }

    public async Task<object> Exchange(IReadOnlyDictionary<string, string> form, CancellationToken ct)
    {
        using var budget = CancellationTokenSource.CreateLinkedTokenSource(ct);
        budget.CancelAfter(TimeSpan.FromSeconds(8)); ct = budget.Token;
        string Get(string name) => form.GetValueOrDefault(name, "");
        if (settings.Mode != "okta" || Get("grant_type") != JwtGrant || Get("client_id") != settings.ManagedClientId) throw new UnauthorizedAccessException();
        await using var secret = await credentials.AcquireAsync(SecretKey(settings, true), ct);
        if (!CryptographicOperations.FixedTimeEquals(SHA256.HashData(secret.Secret.Span), SHA256.HashData(Encoding.UTF8.GetBytes(Get("client_secret"))))) throw new UnauthorizedAccessException();
        var grant = await Validate(Get("assertion"), Authority, issuer, false, "oauth-id-jag+jwt", ct);
        string subject = Claim(grant, "sub"), jti = Claim(grant, "jti");
        if (string.IsNullOrWhiteSpace(subject) || string.IsNullOrWhiteSpace(jti) || Claim(grant, "client_id") != settings.ManagedClientId ||
            !Scope(Claim(grant, "scope")) || (Claim(grant, "resource") != "" && Claim(grant, "resource") != resource) ||
            (Get("resource") != "" && Get("resource") != resource) || (Get("scope") != "" && Get("scope") != "rokorag.search") ||
            grant.IssuedAt > clock.GetUtcNow().UtcDateTime || grant.ValidTo - grant.IssuedAt > TimeSpan.FromMinutes(10)) throw new UnauthorizedAccessException();
        lock (replayGate)
        {
            if (replayDatabase is not null)
            {
                using var database = new Microsoft.Data.Sqlite.SqliteConnection("Data Source=" + replayDatabase);
                database.Open();
                using var transaction = database.BeginTransaction();
                using var command = database.CreateCommand(); command.Transaction = transaction;
                command.CommandText = "CREATE TABLE IF NOT EXISTS used_grants (id TEXT PRIMARY KEY, expires INTEGER NOT NULL); DELETE FROM used_grants WHERE expires <= $now;";
                command.Parameters.AddWithValue("$now", clock.GetUtcNow().ToUnixTimeSeconds()); command.ExecuteNonQuery();
                command.CommandText = "SELECT count(*) FROM used_grants";
                if ((long)command.ExecuteScalar()! >= 200000) throw new UnauthorizedAccessException();
                command.CommandText = "INSERT OR IGNORE INTO used_grants(id, expires) VALUES ($id, $expires)";
                command.Parameters.AddWithValue("$id", Authority + "|" + jti);
                command.Parameters.AddWithValue("$expires", new DateTimeOffset(grant.ValidTo).ToUnixTimeSeconds());
                if (command.ExecuteNonQuery() != 1) throw new UnauthorizedAccessException();
                transaction.Commit();
            }
            foreach (var key in replay.Where(p => p.Value <= clock.GetUtcNow()).Select(p => p.Key).ToArray()) replay.Remove(key);
            if (replay.Count >= 200000 || !replay.TryAdd(jti, new DateTimeOffset(grant.ValidTo))) throw new UnauthorizedAccessException();
        }
        string access = new JsonWebTokenHandler().CreateToken(new SecurityTokenDescriptor
        {
            TokenType = "at+jwt", Issuer = issuer, Audience = resource,
            Claims = new Dictionary<string, object> { ["sub"] = subject, ["scope"] = "rokorag.search", ["generation"] = generation, ["jti"] = Guid.NewGuid().ToString("N") },
            IssuedAt = clock.GetUtcNow().UtcDateTime, NotBefore = clock.GetUtcNow().UtcDateTime, Expires = clock.GetUtcNow().AddMinutes(5).UtcDateTime,
            SigningCredentials = new(new X509SecurityKey(signing), SecurityAlgorithms.RsaSha256)
        });
        return new { access_token = access, token_type = "Bearer", expires_in = 300, scope = "rokorag.search" };
    }

    public void Dispose() { cache.Dispose(); http.Dispose(); }
}
