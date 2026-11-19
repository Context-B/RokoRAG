// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json;
using Microsoft.IdentityModel.JsonWebTokens;
using Microsoft.IdentityModel.Tokens;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Host;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class EnterpriseChatIdentityTests
{
    private const string Tenant = "11111111-1111-1111-1111-111111111111";
    private const string Client = "22222222-2222-2222-2222-222222222222";
    private const string User = "33333333-3333-3333-3333-333333333333";
    private const string Sid = "S-1-5-21-1-2-3-1001";
    private const string Issuer = "https://rokorag.example.test";
    private const string Resource = Issuer + "/mcp";
    private sealed class Clock : TimeProvider
    {
        public DateTimeOffset Now = DateTimeOffset.UtcNow;
        public override DateTimeOffset GetUtcNow() => Now;
    }
    private sealed class Broker(string directorySecret = "secret") : ICredentialBroker
    {
        private sealed class Lease(string secret) : ICredentialLease
        {
            public string Username => "test";
            public ReadOnlyMemory<byte> Secret => Encoding.UTF8.GetBytes(secret);
            public string Version => "1";
            public ValueTask DisposeAsync() => ValueTask.CompletedTask;
        }
        public ValueTask<ICredentialLease> AcquireAsync(CredentialRequest request, CancellationToken ct) =>
            ValueTask.FromResult<ICredentialLease>(new Lease(request.CredentialAlias == "chat-managed-client" ? "managed-secret" : directorySecret));
    }
    private sealed class Provider(RSA key) : HttpMessageHandler
    {
        public int Lookups;
        public bool Fail;
        public string ReturnedUser = User;
        public string? ReturnedSid = Sid;
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            string path = request.RequestUri!.AbsolutePath;
            object body;
            if (path.EndsWith("keys"))
            {
                var jwk = JsonWebKeyConverter.ConvertFromRSASecurityKey(new RsaSecurityKey(key) { KeyId = "provider" });
                body = new { keys = new[] { new { kty = "RSA", kid = "provider", n = jwk.N, e = jwk.E, alg = "RS256", use = "sig" } } };
            }
            else if (path.EndsWith("token"))
            {
                string form = await request.Content!.ReadAsStringAsync(ct);
                Assert.DoesNotContain("onprem_sid", form);
                if (request.RequestUri.Host == "login.microsoftonline.com")
                {
                    Assert.Contains("requested_token_use=on_behalf_of", form);
                    Assert.Contains("assertion=", form);
                }
                else Assert.Contains("client_assertion=", form);
                body = new { access_token = "directory-token" };
            }
            else
            {
                Lookups++;
                Assert.Equal("directory-token", request.Headers.Authorization!.Parameter);
                if (Fail) return new(HttpStatusCode.ServiceUnavailable);
                body = path.Contains("/users/")
                    ? (object)new { id = ReturnedUser, status = "ACTIVE", profile = new { adSid = ReturnedSid } }
                    : new { id = ReturnedUser, onPremisesSecurityIdentifier = ReturnedSid };
            }
            return new(HttpStatusCode.OK) { Content = new StringContent(JsonSerializer.Serialize(body)) };
        }
    }
    private static X509Certificate2 Certificate(RSA key) =>
        new CertificateRequest("CN=test", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)
            .CreateSelfSigned(DateTimeOffset.UtcNow.AddDays(-1), DateTimeOffset.UtcNow.AddDays(1));

    private static string Token(RSA key, Clock clock, bool okta = false, string audience = Client, string user = User, string scope = "rokorag.search", string? jti = null, string? tokenIssuer = null, int? lifetimeMinutes = null)
    {
        var claims = new Dictionary<string, object> { ["sub"] = user };
        if (okta)
        {
            claims["client_id"] = "managed"; claims["resource"] = Resource;
            claims["scope"] = scope; claims["jti"] = jti ?? Guid.NewGuid().ToString();
        }
        else { claims["oid"] = user; claims["tid"] = Tenant; claims["scp"] = scope; }
        return new JsonWebTokenHandler().CreateToken(new SecurityTokenDescriptor
        {
            Issuer = tokenIssuer ?? (okta ? "https://example.okta.com" : $"https://login.microsoftonline.com/{Tenant}/v2.0"),
            Audience = audience, Claims = claims, TokenType = okta ? "oauth-id-jag+jwt" : "JWT",
            IssuedAt = clock.Now.UtcDateTime, NotBefore = clock.Now.UtcDateTime,
            Expires = clock.Now.AddMinutes(lifetimeMinutes ?? (okta ? 5 : 60)).UtcDateTime,
            SigningCredentials = new(new RsaSecurityKey(key) { KeyId = "provider" }, SecurityAlgorithms.RsaSha256)
        });
    }


    // Entra exchanges and caches SID but validates each request.
    [Fact]
    public async Task Entra_exchanges_and_caches_sid_but_validates_each_request()
    {
        using var key = RSA.Create(2048); using var certificate = Certificate(key);
        var clock = new Clock(); var provider = new Provider(key);
        using var identity = new EnterpriseChatIdentity(new("entra", Tenant, Client), new Broker(), certificate,
            Issuer, Resource, new HttpClient(provider), clock);
        string token = Token(key, clock);
        Assert.Equal(Sid, await identity.Resolve(token, default));
        Assert.Equal(Sid, await identity.Resolve(token, default));
        Assert.Equal(1, provider.Lookups);
        // Client approval is checked even when the user's SID is cached.
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(token, default, _ => false));
        Assert.Equal(Sid, await identity.Resolve(token, default, _ => true));
        Assert.Equal(1, provider.Lookups);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(Token(key, clock, audience: "wrong"), default));
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(Token(key, clock, scope: "other"), default));
        clock.Now = clock.Now.AddMinutes(29);
        Assert.Equal(Sid, await identity.Resolve(token, default));
        Assert.Equal(1, provider.Lookups);
        clock.Now = clock.Now.AddMinutes(1);
        provider.Fail = true;
        await Assert.ThrowsAsync<HttpRequestException>(() => identity.Resolve(token, default));
        Assert.Equal(3, provider.Lookups); // One bounded retry on 503.
        clock.Now = clock.Now.AddMinutes(31);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(token, default));
    }

    // Invalid directory identity is not cached.
    [Theory]
    [InlineData(null, User)]
    [InlineData("session-id", User)]
    [InlineData(Sid, "44444444-4444-4444-4444-444444444444")]
    public async Task Invalid_directory_identity_is_not_cached(string? sid, string user)
    {
        using var key = RSA.Create(2048); using var certificate = Certificate(key);
        var clock = new Clock(); var provider = new Provider(key) { ReturnedSid = sid, ReturnedUser = user };
        using var identity = new EnterpriseChatIdentity(new("entra", Tenant, Client), new Broker(), certificate,
            Issuer, Resource, new HttpClient(provider), clock);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(Token(key, clock), default));
        provider.ReturnedSid = Sid; provider.ReturnedUser = User;
        Assert.Equal(Sid, await identity.Resolve(Token(key, clock), default));
        Assert.Equal(2, provider.Lookups);
    }

    // Okta exchanges grant rejects replay and keeps SID out of token.
    [Fact]
    public async Task Okta_exchanges_grant_rejects_replay_and_keeps_sid_out_of_token()
    {
        using var key = RSA.Create(2048); using var certificate = Certificate(key);
        var clock = new Clock(); var provider = new Provider(key) { ReturnedUser = "00utestuser" };
        using var identity = new EnterpriseChatIdentity(new("okta", OktaOrigin: "https://example.okta.com",
            OktaClientId: "directory", ManagedClientId: "managed", OktaKeyId: "key"), new Broker(key.ExportPkcs8PrivateKeyPem()),
            certificate, Issuer, Resource, new HttpClient(provider), clock);
        var form = new Dictionary<string, string> { ["grant_type"] = EnterpriseChatIdentity.JwtGrant,
            ["client_id"] = "managed", ["client_secret"] = "managed-secret",
            ["assertion"] = Token(key, clock, true, Issuer, "00utestuser") };
        var response = JsonSerializer.SerializeToElement(await identity.Exchange(form, default));
        string token = response.GetProperty("access_token").GetString()!;
        var claims = new JsonWebToken(token);
        Assert.False(claims.TryGetClaim("sid", out _));
        Assert.False(claims.TryGetClaim("onprem_sid", out _));
        Assert.Equal(Sid, await identity.Resolve(token, default));
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Exchange(form, default));
        clock.Now = clock.Now.AddMinutes(5);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(token, default));
    }

    // Fresh credentials renew access and expired SID cache without restart.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task Fresh_credentials_renew_access_and_expired_sid_cache_without_restart(bool okta)
    {
        using var key = RSA.Create(2048); using var certificate = Certificate(key);
        var clock = new Clock();
        string user = okta ? "00utestuser" : User;
        var provider = new Provider(key) { ReturnedUser = user };
        var settings = okta ? new EnterpriseChatSettings("okta", OktaOrigin: "https://example.okta.com",
            OktaClientId: "directory", ManagedClientId: "managed", OktaKeyId: "key") : new("entra", Tenant, Client);
        using var identity = new EnterpriseChatIdentity(settings, new Broker(key.ExportPkcs8PrivateKeyPem()),
            certificate, Issuer, Resource, new HttpClient(provider), clock);
        async Task<string> Fresh()
        {
            if (!okta) return Token(key, clock, lifetimeMinutes: 5);
            var form = new Dictionary<string, string> { ["grant_type"] = EnterpriseChatIdentity.JwtGrant,
                ["client_id"] = "managed", ["client_secret"] = "managed-secret",
                ["assertion"] = Token(key, clock, true, Issuer, user) };
            return JsonSerializer.SerializeToElement(await identity.Exchange(form, default)).GetProperty("access_token").GetString()!;
        }
        string initial = await Fresh();
        Assert.Equal(Sid, await identity.Resolve(initial, default));
        clock.Now = clock.Now.AddMinutes(6);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(initial, default));
        Assert.Equal(Sid, await identity.Resolve(await Fresh(), default));
        Assert.Equal(1, provider.Lookups); // Credential renewed while the SID remains cached.
        clock.Now = clock.Now.AddMinutes(25);
        Assert.Equal(Sid, await identity.Resolve(await Fresh(), default));
        Assert.Equal(2, provider.Lookups); // 31 minutes: resolve and cache the SID again.
    }

    // Cache coalesces concurrent misses and isolates identities.
    [Fact]
    public async Task Cache_coalesces_concurrent_misses_and_isolates_identities()
    {
        var clock = new Clock(); using var cache = new ChatSidCache(clock, TimeSpan.FromMinutes(30));
        int calls = 0;
        async Task<string> Lookup(CancellationToken ct) { Interlocked.Increment(ref calls); await Task.Delay(20, ct); return Sid; }
        var results = await Task.WhenAll(Enumerable.Range(0, 20).Select(_ => cache.Resolve("issuer|alice", Lookup, default)));
        Assert.All(results, value => Assert.Equal(Sid, value)); Assert.Equal(1, calls);
        await cache.Resolve("other-issuer|alice", Lookup, default); Assert.Equal(2, calls);
        await cache.Resolve("issuer|bob", Lookup, default); Assert.Equal(3, calls);
    }

    // Okta replay survives restart and configuration generation revokes tokens.
    [Fact]
    public async Task Okta_replay_survives_restart_and_configuration_generation_revokes_tokens()
    {
        using var key = RSA.Create(2048); using var certificate = Certificate(key);
        var clock = new Clock();
        var settings = new EnterpriseChatSettings("okta", OktaOrigin: "https://example.okta.com",
            OktaClientId: "directory", ManagedClientId: "managed", OktaKeyId: "key");
        string database = Path.Combine(Path.GetTempPath(), "rokorag-replay-" + Guid.NewGuid().ToString("N") + ".db");
        var form = new Dictionary<string, string> { ["grant_type"] = EnterpriseChatIdentity.JwtGrant,
            ["client_id"] = "managed", ["client_secret"] = "managed-secret",
            ["assertion"] = Token(key, clock, true, Issuer, "00utestuser") };
        try
        {
            string access;
            using (var first = new EnterpriseChatIdentity(settings, new Broker(), certificate, Issuer, Resource,
                new HttpClient(new Provider(key)), clock, database, "first"))
            {
                access = JsonSerializer.SerializeToElement(await first.Exchange(form, default)).GetProperty("access_token").GetString()!;
            }
            using var second = new EnterpriseChatIdentity(settings, new Broker(), certificate, Issuer, Resource,
                new HttpClient(new Provider(key)), clock, database, "second");
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => second.Exchange(form, default));
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => second.Resolve(access, default));
            form["assertion"] = Token(key, clock, true, "https://wrong.example", "00utestuser");
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => second.Exchange(form, default));
            form["assertion"] = Token(key, clock, true, Issuer, "00utestuser");
            form["client_secret"] = "wrong";
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => second.Exchange(form, default));
        }
        finally { Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools(); File.Delete(database); }
    }

    // Untrusted signing key is rejected.
    [Fact]
    public async Task Untrusted_signing_key_is_rejected()
    {
        using var trusted = RSA.Create(2048); using var attacker = RSA.Create(2048); using var certificate = Certificate(trusted);
        var clock = new Clock(); var provider = new Provider(trusted);
        using var identity = new EnterpriseChatIdentity(new("entra", Tenant, Client), new Broker(), certificate,
            Issuer, Resource, new HttpClient(provider), clock);
        await Assert.ThrowsAsync<UnauthorizedAccessException>(() => identity.Resolve(Token(attacker, clock), default));
        Assert.Equal(0, provider.Lookups);
    }
}
