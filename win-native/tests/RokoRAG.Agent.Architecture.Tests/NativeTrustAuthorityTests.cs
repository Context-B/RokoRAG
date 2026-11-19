using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json;
using RokoRAG.Agent.Management;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.AspNetCore.RateLimiting;
using System.Net.Http.Json;
using RokoRAG.Agent.Host;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Http.Features;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class NativeTrustAuthorityTests : IDisposable
{
    private readonly string directory = Path.Combine(Path.GetTempPath(), "rokorag-trust-tests-" + Guid.NewGuid());
    private readonly Dictionary<string, byte[]> keys = [];
    private readonly Clock time = new();
    private readonly TestAudit auditSink = new();
    private sealed class Clock : TimeProvider
    {
        public DateTimeOffset Now = DateTimeOffset.UtcNow;
        public override DateTimeOffset GetUtcNow() => Now;
    }
    private RSA Key(string name, bool create)
    {
        var key = RSA.Create(3072);
        if (create && !keys.ContainsKey(name)) keys.Add(name, key.ExportRSAPrivateKey());
        else key.ImportRSAPrivateKey(keys[name], out _);
        return key;
    }
    private NativeTrustAuthority Open() => new(directory, Key, time, audit: new(auditSink));

    // Audit outage blocks pairing but allows revocation and existing identity
    // startup.
    [Fact]
    public void AuditOutageBlocksPairingButAllowsRevocationAndExistingIdentityStartup()
    {
        Guid id = Guid.NewGuid();
        using (var trust = Open())
        {
            using var key = RSA.Create(3072);
            Enroll(trust, Code(trust), id, key);
            auditSink.Fail = true;
            Assert.Throws<RokoRAG.Agent.Audit.AuditUnavailableException>(() => trust.CreateCode("https://private.example:7446"));
            trust.Revoke(id);
            Assert.False(trust.IsActive(id));
        }
        using var restarted = Open();
        Assert.False(restarted.IsActive(id));
        using var certificate = restarted.ServingCertificate();
        Assert.NotNull(certificate);
    }

    // Blocked renewal reuses unexpired serving certificate.
    [Fact]
    public void BlockedRenewalReusesUnexpiredServingCertificate()
    {
        time.Now = DateTimeOffset.UtcNow.AddDays(-70);
        using var trust = Open();
        time.Now = DateTimeOffset.UtcNow;
        auditSink.Fail = true;
        using var lifetime = new ServingCertificateLifetime(trust);
        var first = lifetime.Current();
        Assert.Same(first, lifetime.Current());
        Assert.True(first.NotAfter.ToUniversalTime() > DateTime.UtcNow);
    }

    // Pairing outcome failure does not return secret or pretend rollback.
    [Fact]
    public void PairingOutcomeFailureDoesNotReturnSecretOrPretendRollback()
    {
        using var trust = Open();
        auditSink.FailAt = auditSink.Entries.Count + 1;
        var error = Assert.Throws<RokoRAG.Agent.Audit.AuditUnavailableException>(
            () => trust.CreateCode("https://secret-endpoint.example:7446"));
        Assert.True(error.MayHaveChanged);
        Assert.Contains("secret-endpoint.example", File.ReadAllText(Path.Combine(directory, "native-trust-v2.json")));
        Assert.DoesNotContain("secret-endpoint.example", JsonSerializer.Serialize(auditSink.Entries));
        Assert.DoesNotContain("rokorag-pair:", JsonSerializer.Serialize(auditSink.Entries));
    }

    // Pairing address survives restart and unused replacement does not change active
    // address.
    [Fact]
    public void PairingAddressSurvivesRestartAndUnusedReplacementDoesNotChangeActiveAddress()
    {
        using (var trust = Open())
        {
            using var key = RSA.Create(3072);
            Enroll(trust, Code(trust), Guid.NewGuid(), key);
            trust.CreateCode("https://replacement.example:7446");
        }
        using var restarted = Open();
        var status = JsonSerializer.SerializeToElement(restarted.Status(), NativeTrustAuthority.Json);
        Assert.Equal("https://native.example:7446", status.GetProperty("controllers")[0].GetProperty("endpoint").GetString());
        Assert.Equal("https://replacement.example:7446", status.GetProperty("last_pairing_endpoint").GetString());
    }

    // Older pairing without address still loads.
    [Fact]
    public void OlderPairingWithoutAddressStillLoads()
    {
        using (var trust = Open())
        {
            using var key = RSA.Create(3072);
            Enroll(trust, Code(trust), Guid.NewGuid(), key);
        }
        var path = Path.Combine(directory, "native-trust-v2.json");
        var state = System.Text.Json.Nodes.JsonNode.Parse(File.ReadAllText(path))!;
        foreach (var controller in state["controllers"]!.AsArray()) controller!.AsObject().Remove("endpoint");
        foreach (var authorization in state["authorizations"]!.AsArray()) authorization!.AsObject().Remove("endpoint");
        File.WriteAllText(path, state.ToJsonString());
        using var restarted = Open();
        var status = JsonSerializer.SerializeToElement(restarted.Status(), NativeTrustAuthority.Json);
        Assert.True(status.GetProperty("controllers")[0].GetProperty("active").GetBoolean());
        Assert.Equal(JsonValueKind.Null, status.GetProperty("controllers")[0].GetProperty("endpoint").ValueKind);
    }

    // Interrupted initialization resumes same keys.
    [Theory]
    [InlineData(0)]
    [InlineData(1)]
    [InlineData(2)]
    [InlineData(3)]
    public void InterruptedInitializationResumesSameKeys(int persistedKeysBeforeFailure)
    {
        int created = 0;
        RSA FailingKey(string name, bool create)
        {
            if (created == persistedKeysBeforeFailure) throw new CryptographicException("Access denied.");
            var key = Key(name, create);
            created++;
            if (created == persistedKeysBeforeFailure) { key.Dispose(); throw new IOException("Interrupted after key creation."); }
            return key;
        }
        Assert.ThrowsAny<Exception>(() => new NativeTrustAuthority(directory, FailingKey, time, audit: TestAudit.Create()));
        string journal = Path.Combine(directory, "native-trust-v2.json.initializing");
        Guid expected = Guid.Parse(File.ReadAllText(journal));
        var originalKeys = keys.ToDictionary();
        using (var trust = Open()) Assert.Equal(expected, trust.InstanceId);
        Assert.Equal(3, keys.Count);
        foreach (var original in originalKeys) Assert.Equal(original.Value, keys[original.Key]);
        Assert.False(File.Exists(journal));
        using var restarted = Open();
        Assert.Equal(expected, restarted.InstanceId);
    }

    // Legacy lock requires explicit authorization and completed identity never does.
    [Fact]
    public void LegacyLockRequiresExplicitAuthorizationAndCompletedIdentityNeverDoes()
    {
        Directory.CreateDirectory(directory);
        string path = Path.Combine(directory, "native-trust-v2.json");
        File.WriteAllText(path + ".lock", "");
        Assert.Throws<InvalidDataException>(() => Open());
        Assert.Empty(keys);
        Assert.Throws<InvalidDataException>(() => new NativeTrustAuthority(directory, Key, time,
            authorizeIncompleteInitialization: () => false));
        using (var trust = new NativeTrustAuthority(directory, Key, time,
                   authorizeIncompleteInitialization: () => true, audit: TestAudit.Create())) Assert.NotEqual(Guid.Empty, trust.InstanceId);
        File.Delete(path);
        File.WriteAllText(path + ".initializing", Guid.NewGuid().ToString("D"));
        Assert.Throws<InvalidDataException>(() => new NativeTrustAuthority(directory, Key, time,
            authorizeIncompleteInitialization: () => throw new Exception("Must not offer to replace established identity")));
    }

    // Corrupt initialization journal cannot create keys.
    [Fact]
    public void CorruptInitializationJournalCannotCreateKeys()
    {
        Directory.CreateDirectory(directory);
        File.WriteAllText(Path.Combine(directory, "native-trust-v2.json.initializing"), "incomplete");
        Assert.Throws<InvalidDataException>(() => Open());
        Assert.Empty(keys);
    }
    private static string Csr(RSA key) => new CertificateRequest("CN=untrusted requested identity", key,
        HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1).CreateSigningRequestPem();
    private static JsonElement Code(NativeTrustAuthority trust) => JsonDocument.Parse(Convert.FromBase64String(
        trust.CreateCode("https://native.example:7446").Split(':', 3)[2])).RootElement.Clone();
    private static NativeTrustAuthority.Credential Enroll(NativeTrustAuthority trust, JsonElement code, Guid id, RSA key) =>
        trust.Enroll(code.GetProperty("authorization_id").GetGuid(), code.GetProperty("secret").GetString()!, id, Csr(key));

    // HTTPS bootstrap accepts no client certificate and binds snake case enrollment.
    [Fact]
    public async Task HttpsBootstrapAcceptsNoClientCertificateAndBindsSnakeCaseEnrollment()
    {
        using var trust = Open(); using var ephemeral = trust.ServingCertificate();
        // Windows Schannel requires a persisted key; production uses persisted CNG keys.
        using var serving = X509CertificateLoader.LoadPkcs12(ephemeral.Export(X509ContentType.Pkcs12), null);
        using var root = X509Certificate2.CreateFromPem(trust.RootPem);
        var builder = WebApplication.CreateBuilder();
        builder.Services.AddSingleton(trust);
        builder.Services.AddSingleton(new AgentEndpointOptions());
        builder.Services.AddSingleton<TimeProvider>(time);
        builder.Services.AddRateLimiter(options => options.AddFixedWindowLimiter("pairing", limiter => {
            limiter.PermitLimit = 30; limiter.Window = TimeSpan.FromMinutes(1);
        }));
        builder.WebHost.ConfigureKestrel(options => options.Listen(System.Net.IPAddress.Loopback, 0, listen =>
            listen.UseHttps(https => { https.ServerCertificate = serving;
                https.ClientCertificateMode = Microsoft.AspNetCore.Server.Kestrel.Https.ClientCertificateMode.AllowCertificate;
                https.ClientCertificateValidation = (certificate, _, _) => trust.Authenticate(certificate) is not null;
            })));
        await using var app = builder.Build(); app.UseMiddleware<NativeTrustMiddleware>(); app.UseRateLimiter(); app.MapNativeTrust();
        await app.StartAsync();
        try
        {
            using var handler = new HttpClientHandler();
            handler.ServerCertificateCustomValidationCallback = (_, certificate, _, _) => {
                using var chain = new X509Chain(); chain.ChainPolicy.TrustMode = X509ChainTrustMode.CustomRootTrust;
                chain.ChainPolicy.CustomTrustStore.Add(root); chain.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
                return certificate is not null && chain.Build(certificate);
            };
            using var client = new HttpClient(handler) { BaseAddress = new Uri(app.Urls.Single()) };
            Assert.Equal(trust.RootPem, await client.GetStringAsync("/pairing/v3/root"));
            using var key = RSA.Create(3072); var code = Code(trust); var id = Guid.NewGuid();
            using var response = await client.PostAsJsonAsync("/pairing/v3/enroll", new {
                authorization_id = code.GetProperty("authorization_id").GetGuid(),
                secret = code.GetProperty("secret").GetString(), controller_id = id, csr = Csr(key) });
            response.EnsureSuccessStatusCode();
            var result = JsonDocument.Parse(await response.Content.ReadAsStringAsync());
            Assert.Equal(id, result.RootElement.GetProperty("controller_id").GetGuid());
            using var unauthorized = await client.GetAsync("/pairing/v3/status");
            Assert.Equal(System.Net.HttpStatusCode.Forbidden, unauthorized.StatusCode);
            using var clientPublic = X509Certificate2.CreateFromPem(result.RootElement.GetProperty("certificate").GetString()!);
            using var clientWithKey = clientPublic.CopyWithPrivateKey(key);
            using var clientCertificate = X509CertificateLoader.LoadPkcs12(clientWithKey.Export(X509ContentType.Pkcs12), null);
            using var authenticatedHandler = new HttpClientHandler {
                ServerCertificateCustomValidationCallback = handler.ServerCertificateCustomValidationCallback };
            authenticatedHandler.ClientCertificates.Add(clientCertificate);
            using var authenticated = new HttpClient(authenticatedHandler) { BaseAddress = client.BaseAddress };
            using var status = await authenticated.GetAsync("/pairing/v3/status");
            status.EnsureSuccessStatusCode();
            Assert.True((await status.Content.ReadFromJsonAsync<JsonElement>()).GetProperty("active").GetBoolean());
        }
        finally { await app.StopAsync(); }
    }

    private sealed class RequestLifetime : IHttpRequestLifetimeFeature, IDisposable
    {
        private readonly CancellationTokenSource stop = new();
        public CancellationToken RequestAborted { get => stop.Token; set => throw new NotSupportedException(); }
        public void Abort() => stop.Cancel();
        public void Dispose() => stop.Dispose();
    }

    // Revocation aborts active request without waiting for certificate expiry.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task RevocationAbortsActiveRequestWithoutWaitingForCertificateExpiry(bool revokeCertificate)
    {
        using var trust = Open(); using var key = RSA.Create(3072);
        Guid controller = Guid.NewGuid();
        var credential = Enroll(trust, Code(trust), controller, key);
        using var controllerCertificate = X509Certificate2.CreateFromPem(credential.Certificate);
        var issued = credential;
        using var certificate = X509Certificate2.CreateFromPem(issued.Certificate);
        var context = new DefaultHttpContext();
        using var lifetime = new RequestLifetime();
        context.Features.Set<IHttpRequestLifetimeFeature>(lifetime);
        context.Connection.LocalPort = 7444;
        context.Connection.ClientCertificate = certificate;
        bool reached = false;
        var middleware = new NativeTrustMiddleware(async request =>
        {
            reached = true;
            Assert.False(request.RequestAborted.IsCancellationRequested);
            if (revokeCertificate)
            {
                var peer = trust.Authenticate(certificate)!;
                trust.RevokeCertificate(peer.Issuer, peer.Serial);
            }
            else trust.Revoke(controller);
            Assert.True(request.RequestAborted.IsCancellationRequested);
            await Task.CompletedTask;
        }, trust, new AgentEndpointOptions(), time);
        await middleware.InvokeAsync(context).WaitAsync(TimeSpan.FromSeconds(5));
        Assert.True(reached);
    }

    // Lost response is retryable after restart and cannot be reused by another key.
    [Fact]
    public void LostResponseIsRetryableAfterRestartAndCannotBeReusedByAnotherKey()
    {
        using var key = RSA.Create(3072); using var other = RSA.Create(3072);
        var id = Guid.NewGuid(); JsonElement code; NativeTrustAuthority.Credential first;
        using (var trust = Open()) { code = Code(trust); first = Enroll(trust, code, id, key); }
        time.Now += TimeSpan.FromHours(1);
        using var reopened = Open();
        Assert.Equal(first.Certificate, Enroll(reopened, code, id, key).Certificate);
        Assert.Throws<RegistrationException>(() => Enroll(reopened, code, id, other));
        reopened.Revoke(id);
        Assert.Throws<RegistrationException>(() => Enroll(reopened, code, id, key));
    }

    // Application revocation cancels the only pairing.
    [Fact]
    public void ApplicationRevocationCancelsTheOnlyPairing()
    {
        using var trust = Open(); using var key = RSA.Create(3072);
        var id = Guid.NewGuid(); var credential = Enroll(trust, Code(trust), id, key);
        using var cert = X509Certificate2.CreateFromPem(credential.Certificate);
        var peer = Assert.IsType<NativeTrustAuthority.Peer>(trust.Authenticate(cert));
        Assert.Equal("application", peer.Role);
        var lifetime = trust.Lifetime(peer);
        trust.RevokeCertificate(peer.Issuer, peer.Serial);
        Assert.True(lifetime.IsCancellationRequested);
        Assert.Null(trust.Authenticate(cert));
        Assert.Empty(trust.ControllerIds());
    }

    // Expired controller renews using same key but replay and revocation fail.
    [Fact]
    public void ExpiredControllerRenewsUsingSameKeyButReplayAndRevocationFail()
    {
        using var trust = Open(); using var key = RSA.Create(3072);
        var id = Guid.NewGuid(); var first = Enroll(trust, Code(trust), id, key);
        using var original = X509Certificate2.CreateFromPem(first.Certificate);
        time.Now += TimeSpan.FromDays(95);
        Assert.Null(trust.Authenticate(original));
        var challenge = JsonSerializer.SerializeToElement(trust.CreateChallenge(id));
        string nonce = challenge.GetProperty("challenge_id").GetString()!;
        string signature = Convert.ToBase64String(key.SignData(Convert.FromBase64String(challenge.GetProperty("message").GetString()!),
            HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1));
        var result = trust.Renew(id, nonce, signature);
        using var renewed = X509Certificate2.CreateFromPem(result.Certificate);
        Assert.Equal(original.PublicKey.ExportSubjectPublicKeyInfo(), renewed.PublicKey.ExportSubjectPublicKeyInfo());
        Assert.NotNull(trust.Authenticate(renewed));
        Assert.Throws<RegistrationException>(() => trust.Renew(id, nonce, signature));
        trust.Revoke(id);
        Assert.Throws<RegistrationException>(() => trust.CreateChallenge(id));
    }

    // Issuer overlap and missing state fail closed.
    [Fact]
    public void IssuerOverlapAndMissingStateFailClosed()
    {
        using var key = RSA.Create(3072);
        using (var trust = Open())
        {
            time.Now += TimeSpan.FromDays(170);
            var credential = Enroll(trust, Code(trust), Guid.NewGuid(), key);
            using var certificate = X509Certificate2.CreateFromPem(credential.Certificate);
            time.Now += TimeSpan.FromDays(20);
            trust.EnsureCertificates();
            Assert.NotNull(trust.Authenticate(certificate));
        }
        File.Delete(Path.Combine(directory, "native-trust-v2.json"));
        Assert.Throws<InvalidDataException>(() => Open());
    }

    // New code invalidates unused codes and cannot resurrect a replaced pairing.
    [Fact]
    public void NewCodeInvalidatesUnusedCodesAndCannotResurrectAReplacedPairing()
    {
        using var trust = Open(); using var key = RSA.Create(3072);
        var stale = Code(trust); var current = Code(trust); var id = Guid.NewGuid();
        Assert.Throws<RegistrationException>(() => Enroll(trust, stale, id, key));
        Enroll(trust, current, id, key);
        var next = Code(trust);
        Assert.True(trust.IsActive(id));
        var nextId = Guid.NewGuid();
        Enroll(trust, next, nextId, key);
        Assert.Equal(new[] { nextId }, trust.ControllerIds());
        Assert.Throws<RegistrationException>(() => Enroll(trust, current, id, key));
    }

    // Explicit replacement revokes old controller and transfers ownership.
    [Fact]
    public void ExplicitReplacementRevokesOldControllerAndTransfersOwnership()
    {
        using var trust = Open(); using var firstKey = RSA.Create(3072); using var nextKey = RSA.Create(3072);
        var firstId = Guid.NewGuid(); var nextId = Guid.NewGuid();
        var first = Enroll(trust, Code(trust), firstId, firstKey);
        using var firstCert = X509Certificate2.CreateFromPem(first.Certificate);
        var lifetime = trust.Lifetime(trust.Authenticate(firstCert)!);
        var code = JsonDocument.Parse(Convert.FromBase64String(trust.CreateCode("https://native.example:7446", firstId).Split(':', 3)[2])).RootElement;
        Enroll(trust, code, nextId, nextKey);
        Assert.False(trust.IsActive(firstId));
        Assert.True(trust.IsActive(nextId));
        Assert.True(lifetime.IsCancellationRequested);
        Assert.Null(trust.Authenticate(firstCert));
        Assert.Throws<RegistrationException>(() => trust.CreateChallenge(firstId));
    }

    // Enrollment assigns application identity ignoring requested san.
    [Fact]
    public void EnrollmentAssignsApplicationIdentityIgnoringRequestedSan()
    {
        using var trust = Open(); using var key = RSA.Create(3072);
        var request = new CertificateRequest("CN=untrusted", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        var san = new SubjectAlternativeNameBuilder();
        san.AddUri(new Uri("spiffe://evil.example/controller/admin"));
        request.CertificateExtensions.Add(san.Build());
        var code = Code(trust); var id = Guid.NewGuid();
        var result = trust.Enroll(code.GetProperty("authorization_id").GetGuid(),
            code.GetProperty("secret").GetString()!, id, request.CreateSigningRequestPem());
        using var cert = X509Certificate2.CreateFromPem(result.Certificate);
        var peer = Assert.IsType<NativeTrustAuthority.Peer>(trust.Authenticate(cert));
        Assert.Equal("application", peer.Role);
        Assert.Equal(id, peer.ControllerId);
        Assert.DoesNotContain("evil.example", cert.Extensions["2.5.29.17"]!.Format(false));
    }

    // Development protocol upgrade retains root and requires explicit new pairing.
    [Fact]
    public void DevelopmentProtocolUpgradeRetainsRootAndRequiresExplicitNewPairing()
    {
        using var key = RSA.Create(3072);
        string root; NativeTrustAuthority.Credential old;
        using (var trust = Open())
        {
            root = trust.RootPin;
            old = Enroll(trust, Code(trust), Guid.NewGuid(), key);
        }
        string path = Path.Combine(directory, "native-trust-v2.json");
        var previous = System.Text.Json.Nodes.JsonNode.Parse(File.ReadAllText(path))!;
        previous["protocol"] = 2;
        File.WriteAllText(path, previous.ToJsonString());
        using var upgraded = Open();
        Assert.Equal(root, upgraded.RootPin);
        Assert.Empty(upgraded.ControllerIds());
        using var certificate = X509Certificate2.CreateFromPem(old.Certificate);
        Assert.Null(upgraded.Authenticate(certificate));
        Enroll(upgraded, Code(upgraded), Guid.NewGuid(), key);
        Assert.Single(upgraded.ControllerIds());
    }
    public void Dispose() { if (Directory.Exists(directory)) Directory.Delete(directory, true); }
}
