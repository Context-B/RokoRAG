// SPDX-License-Identifier: GPL-3.0-only
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Management;

/// <summary>Protocol 3 authority. One active application pairing, presented by its gateway.</summary>
public sealed class NativeTrustAuthority : IDisposable
{
    public const int Protocol = 3;
    public const string ApplicationRole = "application";
    public static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web)
        { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, MaxDepth = 16 };
    public sealed record Controller(Guid Id, string PublicKey, bool Active, string Certificate, Guid? Replaces = null, string? Endpoint = null);
    public sealed record Authorization(Guid Id, string Hash, DateTimeOffset Expires, Guid? Replace,
        Guid? Controller = null, string? PublicKey = null, string? Endpoint = null);
    public sealed record Issued(string Serial, string Issuer, Guid Controller, string Role, string PublicKey,
        string Certificate, bool Revoked = false);
    public sealed record Issuer(string Key, string Certificate, bool Retired = false);
    public sealed record State(int Protocol, Guid Instance, string RootKey, string Root, string ServingKey,
        string Serving, List<Issuer> Issuers, List<Controller> Controllers, List<Authorization> Authorizations,
        List<Issued> Certificates);
    public sealed record Peer(Guid ControllerId, string Role, string Serial, string Issuer);
    public sealed record Credential(Guid ControllerId, string Certificate, string Chain, string Root,
        string ServerName, int ProtocolVersion = Protocol);
    private sealed record Challenge(Guid Controller, byte[] Message, DateTimeOffset Expires);
    private readonly string path;
    private readonly Func<string, bool, RSA> keys;
    private readonly TimeProvider clock;
    private readonly object gate = new();
    private readonly FileStream lease;
    private readonly Dictionary<string, Challenge> challenges = [];
    private readonly Dictionary<string, CancellationTokenSource> sessions = [];
    private State state;
    public AuditTrail Audit { get; }
    public Guid InstanceId => state.Instance;
    public string ServerName => $"native-{InstanceId:D}.rokorag.invalid";
    public string RootPem => state.Root;
    public string RootPin { get { using var root = X509Certificate2.CreateFromPem(state.Root); return Pin(root.PublicKey); } }
    public bool IsActive(Guid id) { lock (gate) return state.Controllers.Any(c => c.Id == id && c.Active); }
    public Guid[] ControllerIds() { lock (gate) return state.Controllers.Where(c => c.Active).Select(c => c.Id).ToArray(); }
    public event Action<Guid>? ControllerRevoked;

    public NativeTrustAuthority(string directory, Func<string, bool, RSA> keyStore, TimeProvider? time = null,
        Func<bool>? authorizeIncompleteInitialization = null, AuditTrail? audit = null)
    {
        Audit = audit ?? AuditTrail.Unavailable();
        keys = keyStore; clock = time ?? TimeProvider.System;
        Directory.CreateDirectory(directory);
        path = Path.Combine(directory, "native-trust-v2.json");
        bool legacyLock = File.Exists(path + ".lock");
        string journal = path + ".initializing", completed = path + ".initialized";
        lease = new FileStream(path + ".lock", FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        try
        {
            if (File.Exists(path))
            {
                state = JsonSerializer.Deserialize<State>(File.ReadAllBytes(path), Json)
                    ?? throw new InvalidDataException("Invalid Native trust state.");
                Audit.InstanceId = state.Instance;
                if (state.Protocol == 2)
                {
                    using var migrationAudit = Audit.Begin(AuditAction.ControllerRevocation, "protocol-migration", revocation: true);
                    // Preserve the machine identity and configuration, but old multi-role
                    // credentials cannot authorize protocol 3 application traffic.
                    Commit(state with { Protocol = Protocol, Authorizations = [],
                        Controllers = state.Controllers.Select(c => c with { Active = false }).ToList() });
                    migrationAudit.Complete();
                }
                if (state.Controllers.Count(c => c.Active) > 1) throw new InvalidDataException("Multiple active application pairings are invalid.");
                if (state.Protocol != Protocol) throw new InvalidDataException("Unsupported Native trust state.");
                using var root = Attach(state.Root, state.RootKey);
                using var serving = Attach(state.Serving, state.ServingKey);
                foreach (var issuer in state.Issuers.Where(i => !i.Retired)) { using var verified = Attach(issuer.Certificate, issuer.Key); }
            }
            else
            {
                if (File.Exists(completed))
                    throw new InvalidDataException("Native trust state is missing. Restore the established identity; automatic replacement is forbidden.");
                if (!File.Exists(journal) && legacyLock && authorizeIncompleteInitialization?.Invoke() != true)
                    throw new InvalidDataException("Native trust state is missing. Run elevated identity provisioning to authorize recovery of an interrupted first initialization, or restore the established identity.");
                Guid id;
                if (File.Exists(journal))
                {
                    if (!Guid.TryParseExact(File.ReadAllText(journal), "D", out id) || id == Guid.Empty)
                        throw new InvalidDataException("Invalid Native initialization journal; refusing to replace identity.");
                }
                else
                {
                    id = Guid.NewGuid();
                    WriteDurable(journal, Encoding.UTF8.GetBytes(id.ToString("D")));
                }
                Audit.InstanceId = id;
                using var initializeAudit = Audit.Begin(AuditAction.IdentityInitialize, id.ToString("D"));
                string rootName = $"RokoRAG.CA.{id:N}.root", servingName = $"RokoRAG.CA.{id:N}.serving";
                using RSA rootKey = keys(rootName, true);
                var request = Request(rootKey, "RokoRAG private root", true, 1);
                using var root = request.CreateSelfSigned(Now.AddMinutes(-5), Now.AddYears(10));
                using RSA servingKey = keys(servingName, true);
                using var serving = Sign(root, Request(servingKey, "RokoRAG Native", false, 0,
                    serverName: $"native-{id:D}.rokorag.invalid", uri: $"spiffe://rokorag.local/native/{id:D}"), 90);
                state = new(Protocol, id, rootName, root.ExportCertificatePem(), servingName, serving.ExportCertificatePem(), [], [], [], []);
                Commit(state);
                initializeAudit.Complete();
            }
            EnsureServingCertificates();
            // The lock only coordinates processes. This separate durable marker
            // proves an identity completed initialization, even if its state is lost.
            if (!File.Exists(completed)) WriteDurable(completed, Encoding.UTF8.GetBytes(InstanceId.ToString("D")));
            File.Delete(journal);
        }
        catch { lease.Dispose(); throw; }
    }
    private DateTimeOffset Now => clock.GetUtcNow();
    private static string Pin(PublicKey key) => Convert.ToHexStringLower(SHA256.HashData(key.ExportSubjectPublicKeyInfo()));
    private static string Hash(string value) => Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(value)));
    private X509Certificate2 Attach(string pem, string name)
    {
        using var certificate = X509Certificate2.CreateFromPem(pem);
        using var key = keys(name, false);
        return certificate.CopyWithPrivateKey(key);
    }
    private static CertificateRequest Request(RSA key, string name, bool ca, int pathLength,
        string? serverName = null, string? uri = null) => Profile(new CertificateRequest(
            $"CN={name}", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1), ca, pathLength, serverName, uri);
    private static CertificateRequest Profile(CertificateRequest request, bool ca, int pathLength,
        string? serverName = null, string? uri = null)
    {
        request.CertificateExtensions.Add(new X509BasicConstraintsExtension(ca, ca, pathLength, true));
        request.CertificateExtensions.Add(new X509KeyUsageExtension(ca ? X509KeyUsageFlags.KeyCertSign | X509KeyUsageFlags.CrlSign
            : X509KeyUsageFlags.DigitalSignature, true));
        request.CertificateExtensions.Add(new X509SubjectKeyIdentifierExtension(request.PublicKey, false));
        if (!ca || pathLength == 0)
            request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(new OidCollection {
                new Oid(serverName is null ? "1.3.6.1.5.5.7.3.2" : "1.3.6.1.5.5.7.3.1") }, true));
        var san = new SubjectAlternativeNameBuilder();
        if (serverName is not null) san.AddDnsName(serverName);
        if (uri is not null) san.AddUri(new Uri(uri));
        if (serverName is not null || uri is not null) request.CertificateExtensions.Add(san.Build());
        return request;
    }
    private X509Certificate2 Sign(X509Certificate2 issuer, CertificateRequest request, int days)
    {
        request.CertificateExtensions.Add(X509AuthorityKeyIdentifierExtension.CreateFromCertificate(issuer, true, false));
        var before = Now.AddMinutes(-5); var after = Now.AddDays(days);
        if (before < issuer.NotBefore.ToUniversalTime()) before = issuer.NotBefore.ToUniversalTime();
        if (after > issuer.NotAfter.ToUniversalTime()) after = issuer.NotAfter.ToUniversalTime();
        byte[] serial = RandomNumberGenerator.GetBytes(16); serial[0] = (byte)((serial[0] & 0x7f) | 1);
        return request.Create(issuer, before, after, serial);
    }
    public void EnsureCertificates()
    {
        lock (gate)
        {
            using var root = Attach(state.Root, state.RootKey);
            if (root.NotAfter.ToUniversalTime() <= Now.AddDays(90))
                throw new InvalidOperationException("Native root needs administrator replacement; application data must be retained.");
            var latest = state.Issuers.LastOrDefault(i => !i.Retired);
            using var existing = latest is null ? null : X509Certificate2.CreateFromPem(latest.Certificate);
            if (existing is null || existing.NotAfter.ToUniversalTime() <= Now.AddDays(183))
            {
                using var actor = Audit.As(AuditActor.System);
                using var certificateAudit = Audit.Begin(AuditAction.IssuerCertificate, InstanceId.ToString("D"));
                // Renew the issuer certificate with its existing machine key.
                // A non-admin service must never need to create machine keys for
                // routine maintenance. New keys are provisioned by elevated setup.
                string name = latest?.Key ?? (state.Issuers.Count == 0
                    ? $"RokoRAG.CA.{InstanceId:N}.issuer.initial"
                    : $"RokoRAG.CA.{InstanceId:N}.issuer.{Guid.NewGuid():N}");
                using var key = keys(name, latest is null);
                using var issued = Sign(root, Request(key, "RokoRAG client issuer", true, 0), 365);
                Commit(state with { Issuers = [.. state.Issuers, new(name, issued.ExportCertificatePem())] });
                certificateAudit.Complete();
            }
            using var current = X509Certificate2.CreateFromPem(state.Serving);
            if (current.NotAfter.ToUniversalTime() <= Now.AddDays(30))
            {
                using var actor = Audit.As(AuditActor.System);
                using var certificateAudit = Audit.Begin(AuditAction.ServingCertificate, InstanceId.ToString("D"));
                using var key = keys(state.ServingKey, false);
                using var renewed = Sign(root, Request(key, "RokoRAG Native", false, 0, ServerName,
                    $"spiffe://rokorag.local/native/{InstanceId:D}"), 90);
                Commit(state with { Serving = renewed.ExportCertificatePem() });
                certificateAudit.Complete();
            }
        }
    }
    private void EnsureServingCertificates()
    {
        try { EnsureCertificates(); }
        catch (AuditUnavailableException error) when (!error.MayHaveChanged)
        {
            // Audit readiness does not turn an otherwise valid identity into a liveness failure.
            // Existing certificates may continue serving; issuing new credentials remains gated.
            using var current = X509Certificate2.CreateFromPem(state.Serving);
            if (current.NotAfter.ToUniversalTime() <= Now || state.Issuers.Count == 0) throw;
        }
    }
    public X509Certificate2 ServingCertificate() { lock (gate) { EnsureServingCertificates(); return Attach(state.Serving, state.ServingKey); } }
    private string CreateCodeCore(string endpoint, Guid? replace = null)
    {
        if (!Uri.TryCreate(endpoint, UriKind.Absolute, out var uri) || uri.Scheme != "https" ||
            uri.UserInfo != "" || uri.AbsolutePath != "/" || uri.Query != "" || uri.Fragment != "")
            throw new RegistrationException(400, "INVALID_ENDPOINT");
        lock (gate)
        {
            if (replace is { } old && !state.Controllers.Any(c => c.Id == old)) throw new RegistrationException(404, "UNKNOWN_CONTROLLER");
            string secret = Convert.ToBase64String(RandomNumberGenerator.GetBytes(32));
            // Code creation is a local administrator operation. Only the latest unused
            // code can replace the pairing current at the time it was created.
            var active = state.Controllers.SingleOrDefault(c => c.Active);
            if (replace is not null && replace != active?.Id) throw new RegistrationException(409, "PAIRING_CHANGED");
            var auth = new Authorization(Guid.NewGuid(), Hash(secret), Now.AddMinutes(30), active?.Id,
                Endpoint: uri.GetLeftPart(UriPartial.Authority));
            Commit(state with { Authorizations = [.. state.Authorizations.Where(a => a.Controller != null), auth] });
            return "rokorag-pair:v3:" + Convert.ToBase64String(JsonSerializer.SerializeToUtf8Bytes(new {
                protocol_version = Protocol, endpoint = uri.GetLeftPart(UriPartial.Authority), instance_id = InstanceId,
                root_spki_sha256 = RootPin, server_name = ServerName, authorization_id = auth.Id,
                expires_at = auth.Expires, secret }, Json));
        }
    }
    private static CertificateRequest ReadCsr(string csr)
    {
        if (string.IsNullOrWhiteSpace(csr) || csr.Length > 16384) throw new RegistrationException(400, "INVALID_CSR");
        // Default verifies proof of possession; never use SkipSignatureValidation.
        var request = CertificateRequest.LoadSigningRequestPem(csr, HashAlgorithmName.SHA256,
            CertificateRequestLoadOptions.Default, RSASignaturePadding.Pkcs1);
        using RSA? rsa = request.PublicKey.GetRSAPublicKey();
        if (rsa is null || rsa.KeySize < 3072) throw new RegistrationException(400, "RSA_3072_REQUIRED");
        return request;
    }
    private Credential EnrollCore(Guid authorizationId, string secret, Guid controllerId, string csr)
    {
        if (secret is null || secret.Length > 256) throw new RegistrationException(401, "ENROLLMENT_REJECTED");
        var request = ReadCsr(csr); string publicKey = Convert.ToBase64String(request.PublicKey.ExportSubjectPublicKeyInfo());
        lock (gate)
        {
            var auth = state.Authorizations.SingleOrDefault(a => a.Id == authorizationId);
            if (auth is null || !CryptographicOperations.FixedTimeEquals(Convert.FromHexString(auth.Hash), Convert.FromHexString(Hash(secret))))
                throw new RegistrationException(401, "ENROLLMENT_REJECTED");
            if (auth.Controller is { } bound)
            {
                var controller = state.Controllers.Single(c => c.Id == bound);
                if (controller.Id != controllerId || auth.PublicKey != publicKey || !controller.Active)
                    throw new RegistrationException(401, "ENROLLMENT_REJECTED");
                return Result(controller.Id, controller.Certificate);
            }
            if (auth.Expires <= Now || controllerId == Guid.Empty || state.Controllers.Any(c => c.Id == controllerId))
                throw new RegistrationException(401, "ENROLLMENT_REJECTED");
            if (state.Controllers.SingleOrDefault(c => c.Active)?.Id != auth.Replace)
                throw new RegistrationException(409, "PAIRING_CHANGED");
            using var actor = Audit.As(new AuditActor("pairing-authorization", authorizationId.ToString("D")));
            var issued = Issue(controllerId, ApplicationRole, request.PublicKey, 90);
            var controllers = state.Controllers.Select(c => c with { Active = false }).ToList();
            controllers.Add(new(controllerId, publicKey, true, issued.Certificate, auth.Replace, auth.Endpoint));
            Commit(state with { Controllers = controllers, Certificates = [.. state.Certificates, issued],
                Authorizations = state.Authorizations.Select(a => a.Id == auth.Id ? a with { Controller = controllerId, PublicKey = publicKey } : a).ToList() });
            if (auth.Replace is { } previous) Cancel(previous);
            return Result(controllerId, issued.Certificate);
        }
    }
    private Issued Issue(Guid controller, string role, PublicKey publicKey, int days)
    {
        using var operation = Audit.Begin(AuditAction.CertificateIssued, controller.ToString("D"));
        EnsureCertificates();
        var issuer = state.Issuers.Last(i => !i.Retired);
        using var ca = Attach(issuer.Certificate, issuer.Key);
        var request = Profile(new CertificateRequest(new X500DistinguishedName("CN=RokoRAG " + role), publicKey,
            HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1), false, 0,
            // Stable protocol-3 certificate URI; no SPIRE service is involved.
            uri: $"spiffe://rokorag.local/controller/{controller:D}/role/{role}");
        using var cert = Sign(ca, request, days);
        operation.Complete();
        return new(cert.SerialNumber, Pin(ca.PublicKey), controller, role,
            Convert.ToBase64String(publicKey.ExportSubjectPublicKeyInfo()), cert.ExportCertificatePem());
    }
    private Credential Result(Guid id, string pem) => new(id, pem,
        string.Join('\n', state.Issuers.Where(i => !i.Retired).Select(i => i.Certificate)), state.Root, ServerName);
    public object CreateChallenge(Guid controller)
    {
        lock (gate)
        {
            if (!IsActive(controller)) throw new RegistrationException(401, "CONTROLLER_NOT_ACTIVE");
            foreach (var id in challenges.Where(c => c.Value.Expires <= Now).Select(c => c.Key).ToArray()) challenges.Remove(id);
            if (challenges.Count >= 256) throw new RegistrationException(429, "RETRY_LATER");
            string nonce = Convert.ToBase64String(RandomNumberGenerator.GetBytes(32));
            byte[] message = Encoding.UTF8.GetBytes($"rokorag-renew:v3:{InstanceId:D}:{controller:D}:{nonce}");
            challenges[nonce] = new(controller, message, Now.AddMinutes(2));
            return new { challenge_id = nonce, message = Convert.ToBase64String(message) };
        }
    }
    private Credential RenewCore(Guid controllerId, string challengeId, string signature)
    {
        lock (gate)
        {
            if (!challenges.Remove(challengeId, out var challenge) || challenge.Controller != controllerId || challenge.Expires <= Now)
                throw new RegistrationException(401, "INVALID_CHALLENGE");
            var controller = state.Controllers.SingleOrDefault(c => c.Id == controllerId && c.Active)
                ?? throw new RegistrationException(401, "CONTROLLER_NOT_ACTIVE");
            using RSA key = RSA.Create(); key.ImportSubjectPublicKeyInfo(Convert.FromBase64String(controller.PublicKey), out _);
            if (!key.VerifyData(challenge.Message, Convert.FromBase64String(signature), HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1))
                throw new RegistrationException(401, "INVALID_PROOF");
            using var existing = X509Certificate2.CreateFromPem(controller.Certificate);
            using var actor = Audit.As(new AuditActor("controller", controllerId.ToString("D"), existing.SerialNumber));
            var issued = Issue(controllerId, ApplicationRole, existing.PublicKey, 90);
            Commit(state with { Controllers = state.Controllers.Select(c => c.Id == controllerId ? c with { Certificate = issued.Certificate } : c).ToList(),
                Certificates = [.. state.Certificates, issued] });
            return Result(controllerId, issued.Certificate);
        }
    }
    public Peer? Authenticate(X509Certificate2? certificate)
    {
        if (certificate is null) return null;
        lock (gate)
        {
            var issued = state.Certificates.SingleOrDefault(c => c.Serial == certificate.SerialNumber && c.Certificate == certificate.ExportCertificatePem());
            if (issued is null || issued.Role != ApplicationRole || issued.Revoked || !IsActive(issued.Controller)) return null;
            using var root = X509Certificate2.CreateFromPem(state.Root);
            using var chain = new X509Chain();
            chain.ChainPolicy.TrustMode = X509ChainTrustMode.CustomRootTrust;
            chain.ChainPolicy.CustomTrustStore.Add(root);
            chain.ChainPolicy.RevocationMode = X509RevocationMode.NoCheck;
            chain.ChainPolicy.DisableCertificateDownloads = true;
            chain.ChainPolicy.VerificationTime = Now.UtcDateTime;
            chain.ChainPolicy.ApplicationPolicy.Add(new Oid("1.3.6.1.5.5.7.3.2"));
            var issuers = state.Issuers.Where(i => !i.Retired).Select(i => X509Certificate2.CreateFromPem(i.Certificate)).ToArray();
            try
            {
                foreach (var issuer in issuers) chain.ChainPolicy.ExtraStore.Add(issuer);
                if (!chain.Build(certificate) || chain.ChainElements.Count != 3 ||
                    Pin(chain.ChainElements[1].Certificate.PublicKey) != issued.Issuer || !issuers.Any(i => Pin(i.PublicKey) == issued.Issuer)) return null;
                return new(issued.Controller, issued.Role, issued.Serial, issued.Issuer);
            }
            finally { foreach (var issuer in issuers) issuer.Dispose(); }
        }
    }
    public CancellationToken Lifetime(Peer peer)
    {
        lock (gate)
        {
            string key = peer.Issuer + ":" + peer.Serial;
            if (!sessions.TryGetValue(key, out var source)) sessions[key] = source = new();
            if (!IsActive(peer.ControllerId) || state.Certificates.Any(c => c.Issuer == peer.Issuer && c.Serial == peer.Serial && c.Revoked)) source.Cancel();
            return source.Token;
        }
    }
    private void RevokeCore(Guid controller)
    {
        lock (gate)
        {
            Commit(state with { Controllers = state.Controllers.Select(c => c.Id == controller ? c with { Active = false } : c).ToList() });
            Cancel(controller);
        }
    }
    private void RevokeCertificateCore(string issuer, string serial)
    {
        lock (gate)
        {
            var cert = state.Certificates.SingleOrDefault(c => c.Issuer == issuer && c.Serial == serial)
                ?? throw new RegistrationException(404, "UNKNOWN_CERTIFICATE");
            if (cert.Role == ApplicationRole) { Revoke(cert.Controller); return; }
            Commit(state with { Certificates = state.Certificates.Select(c => c == cert ? c with { Revoked = true } : c).ToList() });
            if (sessions.TryGetValue(issuer + ":" + serial, out var source)) source.Cancel();
        }
    }
    private void RetireIssuerCore(string fingerprint)
    {
        lock (gate)
        {
            bool Matches(Issuer issuer) { using var cert = X509Certificate2.CreateFromPem(issuer.Certificate); return Pin(cert.PublicKey) == fingerprint; }
            if (!state.Issuers.Any(Matches)) throw new RegistrationException(404, "UNKNOWN_ISSUER");
            // Compromise retirement disables every controller key authorized by this issuer.
            // Explicit administrator re-enrollment is required, not challenge renewal.
            var affected = state.Certificates.Where(c => c.Issuer == fingerprint && c.Role == ApplicationRole).Select(c => c.Controller).ToHashSet();
            Commit(state with { Issuers = state.Issuers.Select(i => Matches(i) ? i with { Retired = true } : i).ToList(),
                Controllers = state.Controllers.Select(c => affected.Contains(c.Id) ? c with { Active = false } : c).ToList(),
                Certificates = state.Certificates.Select(c => c.Issuer == fingerprint ? c with { Revoked = true } : c).ToList() });
            foreach (var controller in affected) Cancel(controller);
            foreach (var cert in state.Certificates.Where(c => c.Issuer == fingerprint))
                if (sessions.TryGetValue(cert.Issuer + ":" + cert.Serial, out var source)) source.Cancel();
        }
    }
    private static string CertificateTarget(string value) => value.Length is >= 16 and <= 128 && value.All(Uri.IsHexDigit) ? value.ToLowerInvariant() : "invalid-certificate-identifier";
    public string CreateCode(string endpoint, Guid? replace = null)
    {
        using var operation = Audit.Begin(AuditAction.PairingCode, replace?.ToString("D"));
        var result = CreateCodeCore(endpoint, replace); operation.Complete(); return result;
    }
    public Credential Enroll(Guid authorizationId, string secret, Guid controllerId, string csr)
    {
        lock (gate)
        {
            using var operation = Audit.Begin(AuditAction.Enrollment, controllerId.ToString("D"));
            Guid? replaced = state.Controllers.SingleOrDefault(c => c.Active)?.Id;
            using var replacement = replaced is not null && replaced != controllerId
                ? Audit.Begin(AuditAction.PairingReplacement, replaced.Value.ToString("D")) : null;
            var result = EnrollCore(authorizationId, secret, controllerId, csr);
            var actor = new AuditActor("pairing-authorization", authorizationId.ToString("D"));
            replacement?.Complete(actor); operation.Complete(actor); return result;
        }
    }
    public Credential Renew(Guid controllerId, string challengeId, string signature)
    {
        using var operation = Audit.Begin(AuditAction.CertificateRenewal, controllerId.ToString("D"));
        var result = RenewCore(controllerId, challengeId, signature);
        operation.Complete(new AuditActor("controller", controllerId.ToString("D"))); return result;
    }
    public void Revoke(Guid controller)
    {
        using var operation = Audit.Begin(AuditAction.ControllerRevocation, controller.ToString("D"), revocation: true);
        RevokeCore(controller); operation.Complete();
    }
    public void RevokeCertificate(string issuer, string serial)
    {
        using var operation = Audit.Begin(AuditAction.CertificateRevocation, CertificateTarget(issuer) + ":" + CertificateTarget(serial), revocation: true);
        RevokeCertificateCore(issuer, serial); operation.Complete();
    }
    public void RetireIssuer(string fingerprint)
    {
        using var operation = Audit.Begin(AuditAction.IssuerRetirement, CertificateTarget(fingerprint), revocation: true);
        RetireIssuerCore(fingerprint); operation.Complete();
    }
    private void Cancel(Guid controller)
    {
        foreach (var cert in state.Certificates.Where(c => c.Controller == controller))
            if (sessions.TryGetValue(cert.Issuer + ":" + cert.Serial, out var source)) source.Cancel();
        ControllerRevoked?.Invoke(controller);
    }
    public object Status() { lock (gate) return new { instance_id = InstanceId,
        controllers = state.Controllers.Select(c => new { c.Id, c.Active, c.Endpoint }),
        last_pairing_endpoint = state.Authorizations.LastOrDefault()?.Endpoint,
        certificates = state.Certificates.Select(c => new { c.Controller, c.Role, c.Issuer, c.Serial, c.Revoked }) }; }
    private void Commit(State next)
    {
        WriteDurable(path, JsonSerializer.SerializeToUtf8Bytes(next, Json));
        state = next;
    }
    private static void WriteDurable(string destination, byte[] bytes)
    {
        string temporary = destination + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            { file.Write(bytes); file.Flush(true); }
            File.Move(temporary, destination, true);
        }
        finally { File.Delete(temporary); }
    }
    public void Dispose() { lease.Dispose(); foreach (var source in sessions.Values) source.Dispose(); }
}
