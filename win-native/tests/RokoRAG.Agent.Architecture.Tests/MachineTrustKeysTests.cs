using System.Security.Cryptography;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class MachineTrustKeysTests
{
    private sealed class MachineKeyFactAttribute : FactAttribute
    {
        public MachineKeyFactAttribute()
        {
            if (!OperatingSystem.IsWindows()) { Skip = "Requires Windows Software KSP."; return; }
            using var caller = System.Security.Principal.WindowsIdentity.GetCurrent();
            if (!new System.Security.Principal.WindowsPrincipal(caller).IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator))
                Skip = "Run elevated to verify machine-key provisioning.";
        }
    }
    [MachineKeyFact]
    public void SoftwareMachineKeyPersistsSignsAndRejectsPrivateExport()
    {
        if (!OperatingSystem.IsWindows()) return;
        string name = "RokoRAG.Test.CA." + Guid.NewGuid().ToString("N");
        try
        {
            byte[] publicKey;
            using (var key = MachineTrustKeys.Open(name, true))
            {
                Assert.Equal(3072, key.KeySize);
                publicKey = key.ExportSubjectPublicKeyInfo();
                Assert.Throws<CryptographicException>(() => key.ExportPkcs8PrivateKey());
            }
            using var reopened = MachineTrustKeys.Open(name, false);
            Assert.Equal(publicKey, reopened.ExportSubjectPublicKeyInfo());
            using var retry = MachineTrustKeys.Open(name, true);
            Assert.Equal(publicKey, retry.ExportSubjectPublicKeyInfo());
            byte[] message = "test proof"u8.ToArray();
            var signature = reopened.SignData(message, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
            using var verifier = RSA.Create(); verifier.ImportSubjectPublicKeyInfo(publicKey, out _);
            Assert.True(verifier.VerifyData(message, signature, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1));
        }
        finally
        {
            if (CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey))
            {
                using var key = CngKey.Open(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey);
                key.Delete();
            }
        }
    }
}
