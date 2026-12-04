// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Architecture.Tests;

[SupportedOSPlatform("windows")]
public sealed class AgentCertificateStoreTests : IDisposable
{
    private readonly string directory = Path.Combine(Path.GetTempPath(), "rokorag-identity-test-" + Guid.NewGuid().ToString("N"));

    [Fact]
    public void Uninstall_deletes_the_runtime_key_and_can_be_retried()
    {
        var store = new AgentCertificateStore(directory);
        using (store.LoadOrCreate()) { }
        string name = store.KeyName;
        Assert.True(CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider));
        AgentCertificateStore.RemoveStoredKeys(store.IdentityDirectory);
        AgentCertificateStore.RemoveStoredKeys(store.IdentityDirectory);
        Assert.False(CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider));
    }

    // Move the identity directory after creation and compare the loaded key name and
    // certificate bytes against the original.
    [Fact]
    public void Migrated_metadata_survives_a_directory_move_without_changing_key_or_certificate()
    {
        string originalPath = Path.Combine(directory, "one"), movedPath = Path.Combine(directory, "two");
        AgentCertificateStore originalStore = new(originalPath);
        byte[] original; string keyName;
        using (var certificate = originalStore.LoadOrCreate()) { original = certificate.RawData; keyName = originalStore.KeyName; }
        Directory.Move(originalPath, movedPath);
        var moved = new AgentCertificateStore(movedPath);
        using var loaded = moved.LoadOrCreate();
        Assert.Equal(keyName, moved.KeyName);
        Assert.Equal(original, loaded.RawData);
    }

    // Start with the path-derived key and a certificate of either validity state.
    // Migration preserves both credentials while writing key identity metadata.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void Legacy_certificate_adopts_its_existing_key_without_replacement(bool expired)
    {
        var store = new AgentCertificateStore(directory);
        // Construct the former path-derived identity, with no metadata file.
        string legacyName = store.KeyName;
        Directory.CreateDirectory(store.IdentityDirectory);
        using var key = CngKey.Create(CngAlgorithm.Rsa, legacyName, new CngKeyCreationParameters {
            Provider = CngProvider.MicrosoftSoftwareKeyStorageProvider, ExportPolicy = CngExportPolicies.None });
        using var rsa = new RSACng(key);
        using var original = new CertificateRequest("CN=legacy", rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)
            .CreateSelfSigned(DateTimeOffset.UtcNow.AddDays(-2), DateTimeOffset.UtcNow.AddDays(expired ? -1 : 1));
        File.WriteAllText(store.PublicCertificatePath, original.ExportCertificatePem());
        store.MigrateExistingIdentity();
        using var loaded = X509CertificateLoader.LoadCertificateFromFile(store.PublicCertificatePath);
        Assert.Equal(original.RawData, loaded.RawData);
        Assert.Equal(legacyName, store.KeyName);
        Assert.True(File.Exists(Path.Combine(store.IdentityDirectory, "key-identity.json")));
    }

    // Renew an active or expired identity and verify that the certificate rotates
    // while the key and registration state survive.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void Renewal_preserves_key_and_state_even_after_expiry(bool expired)
    {
        var store = new AgentCertificateStore(directory);
        using var original = store.LoadOrCreate();
        string keyName = store.KeyName;
        if (expired)
        {
            using var key = CngKey.Open(keyName, CngProvider.MicrosoftSoftwareKeyStorageProvider);
            using var rsa = new RSACng(key);
            using var old = new CertificateRequest("CN=expired", rsa, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)
                .CreateSelfSigned(DateTimeOffset.UtcNow.AddDays(-5), DateTimeOffset.UtcNow.AddDays(-1));
            File.WriteAllText(store.PublicCertificatePath, old.ExportCertificatePem());
            Assert.Throws<CryptographicException>(() => store.LoadOrCreate());
        }
        string state = Path.Combine(store.IdentityDirectory, "registration-state.json");
        File.WriteAllText(state, "preserved registration");
        File.WriteAllText(state + ".lock", "");
        using (var active = new FileStream(state + ".lock", FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            Assert.Throws<IOException>(() => store.Renew());
        using var lease = store.AcquireRuntimeLease();
        Assert.Throws<IOException>(() => store.AcquireRuntimeLease());
        using var renewed = store.Renew();
        Assert.NotEqual(original.Thumbprint, renewed.Thumbprint);
        Assert.Equal(original.GetPublicKey(), renewed.GetPublicKey());
        Assert.Equal(keyName, store.KeyName);
        Assert.Equal("preserved registration", File.ReadAllText(state));
        using var reloaded = store.LoadOrCreate();
        Assert.Equal(renewed.RawData, reloaded.RawData);
    }

    // Restart reuses identity and public export contains no private key.
    [Fact]
    public void Restart_reuses_identity_and_public_export_contains_no_private_key()
    {
        AgentCertificateStore store = new(directory);
        using X509Certificate2 original = store.LoadOrCreate();
        using X509Certificate2 loaded = new AgentCertificateStore(directory).LoadOrCreate();
        Assert.Equal(original.RawData, loaded.RawData);
        using RSA privateKey = loaded.GetRSAPrivateKey()!;
        using RSA publicKey = original.GetRSAPublicKey()!;
        byte[] data = "proof of possession"u8.ToArray();
        Assert.True(publicKey.VerifyData(data, privateKey.SignData(data, HashAlgorithmName.SHA256,
            RSASignaturePadding.Pkcs1), HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1));
        using X509Certificate2 exported = X509CertificateLoader.LoadCertificateFromFile(store.PublicCertificatePath);
        Assert.False(exported.HasPrivateKey);
        Assert.Equal(original.RawData, exported.RawData);
        Assert.Empty(Directory.GetFiles(store.IdentityDirectory, "*.tmp"));
    }

    // Private identity is nonexportable and directory access is restricted.
    [Fact]
    public void Private_identity_is_nonexportable_and_directory_access_is_restricted()
    {
        AgentCertificateStore store = new(directory);
        using X509Certificate2 certificate = store.LoadOrCreate();
        using CngKey key = CngKey.Open(store.KeyName, CngProvider.MicrosoftSoftwareKeyStorageProvider);
        Assert.False(key.IsMachineKey);
        Assert.Equal(CngExportPolicies.None, key.ExportPolicy);
        Assert.Throws<CryptographicException>(() => key.Export(CngKeyBlobFormat.Pkcs8PrivateBlob));
        Assert.Throws<CryptographicException>(() => certificate.Export(X509ContentType.Pkcs12));
        DirectorySecurity security = new DirectoryInfo(store.IdentityDirectory).GetAccessControl();
        Assert.True(security.AreAccessRulesProtected);
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        HashSet<string> allowed = [identity.User!.Value, "S-1-5-18", "S-1-5-32-544"];
        foreach (FileSystemAccessRule rule in security.GetAccessRules(true, true, typeof(SecurityIdentifier)))
            Assert.Contains(rule.IdentityReference.Value, allowed);
        foreach (FileSystemAccessRule rule in new FileInfo(store.PublicCertificatePath).GetAccessControl()
                     .GetAccessRules(true, true, typeof(SecurityIdentifier)))
            Assert.Contains(rule.IdentityReference.Value, allowed);
    }

    // Corrupt identity is not silently replaced.
    [Fact]
    public void Corrupt_identity_is_not_silently_replaced()
    {
        AgentCertificateStore store = new(directory);
        using X509Certificate2 certificate = store.LoadOrCreate();
        byte[] corrupted = "broken identity"u8.ToArray();
        File.WriteAllBytes(store.PublicCertificatePath, corrupted);
        Assert.Throws<CryptographicException>(() => store.LoadOrCreate());
        Assert.Equal(corrupted, File.ReadAllBytes(store.PublicCertificatePath));
    }

    // Missing private key does not replace the public identity.
    [Fact]
    public void Missing_private_key_does_not_replace_the_public_identity()
    {
        AgentCertificateStore store = new(directory);
        byte[] original;
        using (X509Certificate2 certificate = store.LoadOrCreate()) original = certificate.RawData;
        using (CngKey key = CngKey.Open(store.KeyName, CngProvider.MicrosoftSoftwareKeyStorageProvider)) key.Delete();
        Assert.Throws<CryptographicException>(() => store.LoadOrCreate());
        using X509Certificate2 saved = X509CertificateLoader.LoadCertificateFromFile(store.PublicCertificatePath);
        Assert.Equal(original, saved.RawData);
    }

    // Missing public certificate does not replace the private identity.
    [Fact]
    public void Missing_public_certificate_does_not_replace_the_private_identity()
    {
        AgentCertificateStore store = new(directory);
        using X509Certificate2 certificate = store.LoadOrCreate();
        File.Delete(store.PublicCertificatePath);
        Assert.Throws<CryptographicException>(() => store.LoadOrCreate());
        using CngKey key = CngKey.Open(store.KeyName, CngProvider.MicrosoftSoftwareKeyStorageProvider);
        using RSACng rsa = new(key);
        using RSA publicKey = certificate.GetRSAPublicKey()!;
        Assert.Equal(publicKey.ExportSubjectPublicKeyInfo(), rsa.ExportSubjectPublicKeyInfo());
    }

    // Separate installations get distinct identities.
    [Fact]
    public void Separate_installations_get_distinct_identities()
    {
        using X509Certificate2 first = new AgentCertificateStore(Path.Combine(directory, "one")).LoadOrCreate();
        using X509Certificate2 second = new AgentCertificateStore(Path.Combine(directory, "two")).LoadOrCreate();
        Assert.NotEqual(first.Thumbprint, second.Thumbprint);
    }

    // Concurrent initialization cannot overwrite an identity.
    [Fact]
    public void Concurrent_initialization_cannot_overwrite_an_identity()
    {
        AgentCertificateStore store = new(directory);
        using X509Certificate2 original = store.LoadOrCreate();
        using (FileStream held = new(Path.Combine(store.IdentityDirectory, "identity.lock"),
                   FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            Assert.Throws<IOException>(() => store.LoadOrCreate());
        using X509Certificate2 loaded = store.LoadOrCreate();
        Assert.Equal(original.RawData, loaded.RawData);
    }

    // Reloaded certificate serves TLS without installing os trust.
    [Fact]
    public async Task Reloaded_certificate_serves_tls_without_installing_os_trust()
    {
        AgentCertificateStore store = new(directory);
        using (X509Certificate2 created = store.LoadOrCreate()) { }
        using X509Certificate2 certificate = store.LoadOrCreate();
        WebApplicationBuilder builder = WebApplication.CreateBuilder();
        builder.WebHost.ConfigureKestrel(options => options.Listen(IPAddress.Loopback, 0,
            listen => listen.UseHttps(certificate)));
        await using WebApplication app = builder.Build();
        app.MapGet("/", () => "paired TLS");
        await app.StartAsync();
        try
        {
            using HttpClientHandler handler = new();
            handler.ServerCertificateCustomValidationCallback = (_, peer, _, _) =>
                peer is not null && CryptographicOperations.FixedTimeEquals(
                    peer.GetCertHash(HashAlgorithmName.SHA256), certificate.GetCertHash(HashAlgorithmName.SHA256));
            using HttpClient client = new(handler);
            Assert.Equal("paired TLS", await client.GetStringAsync(app.Urls.Single()));
            using HttpClientHandler rejectHandler = new();
            rejectHandler.ServerCertificateCustomValidationCallback = (_, _, _, _) => false;
            using HttpClient rejected = new(rejectHandler);
            await Assert.ThrowsAsync<HttpRequestException>(() => rejected.GetStringAsync(app.Urls.Single()));
        }
        finally { await app.StopAsync(); }
    }

    public void Dispose()
    {
        foreach (string path in new[] { directory, Path.Combine(directory, "one"), Path.Combine(directory, "two") })
        {
            string name = new AgentCertificateStore(path).KeyName;
            if (CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider))
            {
                using CngKey key = CngKey.Open(name, CngProvider.MicrosoftSoftwareKeyStorageProvider);
                key.Delete();
            }
        }
        if (Directory.Exists(directory)) Directory.Delete(directory, recursive: true);
    }
}
