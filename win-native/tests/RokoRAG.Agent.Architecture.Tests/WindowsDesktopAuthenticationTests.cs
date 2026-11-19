using System.Net;
using System.Net.Http.Json;
using System.Net.Security;
using System.Security.Principal;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.AccessControl;
using RokoRAG.Agent.Host;
using Xunit;

namespace RokoRAG.Agent.Architecture.Tests;

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class WindowsDesktopAuthenticationTests
{
    private sealed class Clock : TimeProvider
    {
        public DateTimeOffset Now = DateTimeOffset.UtcNow;
        public override DateTimeOffset GetUtcNow() => Now;
    }
    // Sessions expire revoke and separate stores.
    [Fact]
    public void SessionsExpireRevokeAndSeparateStores()
    {
        if (!OperatingSystem.IsWindows()) return;
        // Convert a primary process identity to an impersonation token for this unit test.
        using var current = WindowsIdentity.GetCurrent();
        WindowsIdentity.RunImpersonated(current.AccessToken, () =>
        {
            using var identity = WindowsIdentity.GetCurrent();
            var clock = new Clock();
            using var sessions = new WindowsDesktopSessions(clock, 1);
            using var other = new WindowsDesktopSessions();
            string token = sessions.Issue(identity);
            using var lease = sessions.Acquire(token);
            Assert.Equal(identity.User, lease!.User);
            Assert.Null(other.Acquire(token));
            Assert.Throws<InvalidOperationException>(() => sessions.Issue(identity));
            clock.Now += TimeSpan.FromSeconds(301);
            Assert.Null(sessions.Acquire(token));
            string next = sessions.Issue(identity);
            sessions.Revoke();
            Assert.Null(sessions.Acquire(next));
            // Already acquired leases stay safe until their own disposal.
            Assert.Equal(identity.User, lease.User);
        });
    }
    // Invalid endpoint configuration rejected.
    [Fact]
    public void InvalidEndpointConfigurationRejected()
    {
        Assert.Throws<ArgumentException>(() => WindowsDesktopAuthentication.Validate(
            new("http://host/auth/windows/token", "0.0.0.0", 17443, @"C:\cert.pem", @"C:\key.pem")));
    }

    // Pairing gate and disposal invalidate session authorization.
    [Fact]
    public async Task PairingGateAndDisposalInvalidateSessionAuthorization()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-windows-auth-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            using var rsa = RSA.Create(2048);
            var request = new CertificateRequest("CN=localhost", rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
            using var certificate = request.CreateSelfSigned(DateTimeOffset.UtcNow.AddMinutes(-1), DateTimeOffset.UtcNow.AddDays(1));
            string certPath = Path.Combine(directory, "cert.pem"), keyPath = Path.Combine(directory, "key.pem");
            await File.WriteAllTextAsync(certPath, certificate.ExportCertificatePem());
            await File.WriteAllTextAsync(keyPath, rsa.ExportPkcs8PrivateKeyPem());
            bool active = true;
            await using var auth = new WindowsDesktopAuthentication(
                new("https://localhost:17443/auth/windows/token", "127.0.0.1", 17443, certPath, keyPath),
                "https://rag.example/mcp", () => active);
            using var current = WindowsIdentity.GetCurrent();
            string token = WindowsIdentity.RunImpersonated(current.AccessToken, () =>
            {
                using var impersonated = WindowsIdentity.GetCurrent();
                return auth.Sessions.Issue(impersonated);
            });
            Assert.Equal(current.User!.Value, auth.ResolveSid(token));
            string file = Path.Combine(directory, "readable.txt");
            await File.WriteAllTextAsync(file, "fixture");
            var decisions = await auth.AuthorizeAsync(token, [new(file, "read")], default);
            Assert.Equal(RokoRAG.Agent.FileAuthz.FileAuthorizationResult.Allow, decisions[0].Result);
            var info = new FileInfo(file);
            var acl = info.GetAccessControl();
            acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(WellKnownSidType.WorldSid, null),
                FileSystemRights.ReadData, AccessControlType.Deny));
            info.SetAccessControl(acl);
            decisions = await auth.AuthorizeAsync(token, [new(file, "read")], default);
            Assert.Equal(RokoRAG.Agent.FileAuthz.FileAuthorizationResult.Deny, decisions[0].Result);
            WindowsIdentity.RunImpersonated(current.AccessToken, () =>
                Assert.Throws<UnauthorizedAccessException>(() => { using var stream = File.OpenRead(file); }));
            active = false;
            Assert.Null(auth.ResolveSid(token));
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => auth.AuthorizeAsync(token, [new(file, "read")], default));
            active = true;
            auth.Sessions.Revoke();
            Assert.Null(auth.ResolveSid(token));
        }
        finally { Directory.Delete(directory, true); }
    }
}
