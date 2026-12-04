// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Net;
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;

namespace RokoRAG.Agent.Credentials;

/// <summary>Owns the Agent's private TLS identity; never installs OS trust.</summary>
[SupportedOSPlatform("windows")]
public sealed class AgentCertificateStore(string dataDirectory, bool encryption = false)
{
    public string IdentityDirectory { get; } = Path.Combine(Path.GetFullPath(dataDirectory), "identity");
    private string LegacyKeyName => "RokoRAG.Agent.Tls.v1." + Convert.ToHexString(SHA256.HashData(
        System.Text.Encoding.UTF8.GetBytes(IdentityDirectory.ToUpperInvariant())));
    private string MetadataPath => Path.Combine(IdentityDirectory, "key-identity.json");
    private sealed record KeyIdentity(int Version, string KeyName);
    public string KeyName
    {
        get
        {
            RejectLink(MetadataPath);
            if (!File.Exists(MetadataPath)) return LegacyKeyName;
            var metadata = JsonSerializer.Deserialize<KeyIdentity>(File.ReadAllText(MetadataPath));
            if (metadata is not { Version: 1 } || string.IsNullOrWhiteSpace(metadata.KeyName) ||
                !metadata.KeyName.StartsWith("RokoRAG.Agent.Tls.v1.", StringComparison.Ordinal))
                throw new CryptographicException("Invalid Native key identity metadata; restore it from backup.");
            return metadata.KeyName;
        }
    }
    public string PublicCertificatePath => Path.Combine(IdentityDirectory, "agent-certificate.pem");

    // Run inside the service so the software provider opens the runtime user's
    // key store. Verify the public certificate before deleting a named key.
    public static void RemoveStoredKeys(string directory)
    {
        RejectLink(directory);
        var store = new AgentCertificateStore(Path.GetDirectoryName(directory)!);
        if (File.Exists(Path.Combine(directory, "agent-certificate.pem")) &&
            string.Equals(directory, store.IdentityDirectory, StringComparison.OrdinalIgnoreCase))
        {
            RejectLink(store.PublicCertificatePath);
            string name = store.KeyName;
            if (CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider))
            {
                using var key = OpenExistingKey(name);
                using var rsa = new RSACng(key);
                using var certificate = X509CertificateLoader.LoadCertificateFromFile(store.PublicCertificatePath);
                using var verified = certificate.CopyWithPrivateKey(rsa);
                key.Delete();
            }
        }
        foreach (string child in Directory.GetDirectories(directory)) RemoveStoredKeys(child);
    }

    // Held by the host throughout its lifetime and by offline certificate maintenance.
    public FileStream AcquireRuntimeLease()
    {
        SecureDirectory();
        string path = Path.Combine(IdentityDirectory, "runtime.lock");
        RejectLink(path);
        return new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    }

    private void SaveKeyIdentity(string name)
    {
        if (!File.Exists(MetadataPath))
            WriteAtomically(MetadataPath, JsonSerializer.SerializeToUtf8Bytes(new KeyIdentity(1, name)), overwrite: false);
    }

    private static CngKey OpenExistingKey(string name)
    {
        try { return CngKey.Open(name, CngProvider.MicrosoftSoftwareKeyStorageProvider); }
        catch (CryptographicException error)
        {
            throw new CryptographicException("Native's stored private key is missing or inaccessible. Run under the original Windows runtime account and preserve/restore its CNG key store and Native data. Pairing recovery cannot recreate this key.", error);
        }
    }

    public void MigrateExistingIdentity()
    {
        // Dormant chat stores must also adopt their legacy key names before a
        // directory move, even when chat is disabled or its certificate expired.
        if (!File.Exists(PublicCertificatePath)) return;
        SecureDirectory();
        string path = Path.Combine(IdentityDirectory, "identity.lock");
        RejectLink(path);
        using var lease = new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        RejectLink(PublicCertificatePath);
        using var stored = X509CertificateLoader.LoadCertificateFromFile(PublicCertificatePath);
        string name = KeyName;
        using var key = OpenExistingKey(name);
        using var rsa = new RSACng(key);
        using var verified = stored.CopyWithPrivateKey(rsa);
        SaveKeyIdentity(name);
    }

    public X509Certificate2 Renew()
    {
        SecureDirectory();
        string registrationLock = Path.Combine(IdentityDirectory, "registration-state.json.lock");
        RejectLink(registrationLock);
        // Older hosts do not hold runtime.lock, but do hold the registration lock.
        using var registrationLease = new FileStream(registrationLock, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        string identityLock = Path.Combine(IdentityDirectory, "identity.lock");
        RejectLink(identityLock);
        using var lease = new FileStream(identityLock, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        RejectLink(PublicCertificatePath);
        using var stored = X509CertificateLoader.LoadCertificateFromFile(PublicCertificatePath);
        string name = KeyName;
        using var key = OpenExistingKey(name);
        using var rsa = new RSACng(key);
        using var verified = stored.CopyWithPrivateKey(rsa); // Verify the original key even after expiry.
        SaveKeyIdentity(name);
        var renewed = CreateCertificate(rsa, encryption);
        try
        {
            WriteAtomically(PublicCertificatePath, System.Text.Encoding.ASCII.GetBytes(renewed.ExportCertificatePem()), overwrite: true);
            return renewed;
        }
        catch { renewed.Dispose(); throw; }
    }

    public X509Certificate2 LoadOrCreate()
    {
        SecureDirectory();
        string lockPath = Path.Combine(IdentityDirectory, "identity.lock");
        RejectLink(lockPath);
        using FileStream identityLock = new(lockPath, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        RejectLink(PublicCertificatePath);
        if (File.Exists(PublicCertificatePath))
        {
            using X509Certificate2 stored = X509CertificateLoader.LoadCertificateFromFile(PublicCertificatePath);
            using CngKey existingKey = OpenExistingKey(KeyName);
            using RSACng rsa = new(existingKey);
            var verified = stored.CopyWithPrivateKey(rsa);
            try
            {
                SaveKeyIdentity(KeyName);
                if (stored.NotAfter.ToUniversalTime() <= DateTime.UtcNow)
                    throw new CryptographicException("Native certificate expired. Stop Native, run RokoRAG.Agent.Host.exe --renew-certificate under the original runtime account, then restart Native. See docs/registration.md for identity recovery.");
                return verified;
            }
            catch { verified.Dispose(); throw; }
        }

        if (File.Exists(MetadataPath) || CngKey.Exists(KeyName, CngProvider.MicrosoftSoftwareKeyStorageProvider))
            throw new CryptographicException("The Agent private key exists but its certificate is missing. Restore the identity metadata; it will not be replaced automatically.");
        CngKeyCreationParameters parameters = new()
        {
            Provider = CngProvider.MicrosoftSoftwareKeyStorageProvider,
            ExportPolicy = CngExportPolicies.None,
            // A self-signed encryption certificate must use this key once to
            // sign the certificate it carries. The certificate's key-usage
            // extension below still restricts consumers to encryption.
            KeyUsage = encryption ? CngKeyUsages.Decryption | CngKeyUsages.Signing : CngKeyUsages.Signing,
            KeyCreationOptions = CngKeyCreationOptions.None
        };
        parameters.Parameters.Add(new CngProperty("Length", BitConverter.GetBytes(3072), CngPropertyOptions.None));
        string newKeyName = "RokoRAG.Agent.Tls.v1." + Guid.NewGuid().ToString("N");
        using CngKey key = CngKey.Create(CngAlgorithm.Rsa, newKeyName, parameters);
        using RSACng privateKey = new(key);
        X509Certificate2? certificate = null;
        try
        {
            certificate = CreateCertificate(privateKey, encryption);
            SaveKeyIdentity(newKeyName);
            WriteAtomically(PublicCertificatePath,
                System.Text.Encoding.ASCII.GetBytes(certificate.ExportCertificatePem()), overwrite: false);
            return certificate;
        }
        catch
        {
            certificate?.Dispose();
            // Once metadata is durable, preserve the key even if writing the PEM
            // failed. Never leave durable identity metadata referring to a deleted key.
            if (!File.Exists(PublicCertificatePath) && !File.Exists(MetadataPath)) key.Delete();
            throw;
        }
    }

    private static X509Certificate2 CreateCertificate(RSA key, bool encryption)
    {
        CertificateRequest request = new(
            $"CN=RokoRAG Agent {Guid.NewGuid():D}", key, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false, false, 0, true));
        request.CertificateExtensions.Add(new X509KeyUsageExtension(encryption ?
            X509KeyUsageFlags.KeyEncipherment | X509KeyUsageFlags.DataEncipherment :
            X509KeyUsageFlags.DigitalSignature, true));
        if (!encryption) request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(
            new OidCollection { new("1.3.6.1.5.5.7.3.1") }, true));
        SubjectAlternativeNameBuilder names = new();
        names.AddDnsName("localhost");
        names.AddDnsName(Environment.MachineName);
        names.AddIpAddress(IPAddress.Loopback);
        names.AddIpAddress(IPAddress.IPv6Loopback);
        request.CertificateExtensions.Add(names.Build());
        DateTimeOffset now = DateTimeOffset.UtcNow;
        return request.CreateSelfSigned(now.AddMinutes(-5), now.AddYears(2));
    }

    private void SecureDirectory()
    {
        Directory.CreateDirectory(Path.GetDirectoryName(IdentityDirectory)!);
        RejectLink(IdentityDirectory);
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        SecurityIdentifier account = identity.User ?? throw new InvalidOperationException("Missing Windows account SID.");
        DirectorySecurity security = new();
        security.SetOwner(account);
        security.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
        foreach (SecurityIdentifier principal in new[]
        {
            account,
            new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
            new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null)
        }.Distinct())
        {
            security.AddAccessRule(new FileSystemAccessRule(principal, FileSystemRights.FullControl,
                InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
                PropagationFlags.None, AccessControlType.Allow));
        }
        DirectoryInfo directory = new(IdentityDirectory);
        if (directory.Exists)
        {
            var owner = directory.GetAccessControl().GetOwner(typeof(SecurityIdentifier));
            string provisioned = Path.Combine(IdentityDirectory, "provisioned-runtime-sid");
            RejectLink(provisioned);
            bool firstServiceStart = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null).Equals(owner)
                && File.Exists(provisioned) && File.ReadAllText(provisioned) == account.Value;
            if (!account.Equals(owner) && !firstServiceStart)
                throw new UnauthorizedAccessException("The Agent identity directory belongs to another account. Run under the original service account.");
            directory.SetAccessControl(security);
        }
        else { directory.Create(security); }
    }

    private static void RejectLink(string path)
    {
        if ((File.Exists(path) || Directory.Exists(path)) &&
            (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("The Agent identity store cannot use symbolic links or junctions.");
    }

    private static void WriteAtomically(string path, byte[] bytes, bool overwrite)
    {
        RejectLink(path);
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (FileStream output = new(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                output.Write(bytes);
                output.Flush(flushToDisk: true);
            }
            File.Move(temporary, path, overwrite);
        }
        finally { File.Delete(temporary); }
    }
}
