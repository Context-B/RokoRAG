// SPDX-License-Identifier: GPL-3.0-only
using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;

namespace RokoRAG.Agent.Credentials;

[SupportedOSPlatform("windows")]
public static class MachineTrustKeys
{
    public static RSA Open(string name, bool create) => Open(name, create, null);
    public static RSA Open(string name, bool create, SecurityIdentifier? runtimeAccount)
    {
        if (!create) return new RSACng(CngKey.Open(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey));
        if (CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey))
            // Initialization journals reserve the name before key creation. A
            // retry opens that same key and must never overwrite it.
            return Open(name, false, runtimeAccount);
        var sid = runtimeAccount ?? WindowsIdentity.GetCurrent().User ?? throw new UnauthorizedAccessException();
        var descriptor = new RawSecurityDescriptor($"D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;{sid.Value})");
        byte[] security = new byte[descriptor.BinaryLength]; descriptor.GetBinaryForm(security, 0);
        var parameters = new CngKeyCreationParameters {
            Provider = CngProvider.MicrosoftSoftwareKeyStorageProvider, ExportPolicy = CngExportPolicies.None,
            KeyCreationOptions = CngKeyCreationOptions.MachineKey, KeyUsage = CngKeyUsages.Signing };
        parameters.Parameters.Add(new CngProperty("Length", BitConverter.GetBytes(3072), CngPropertyOptions.None));
        parameters.Parameters.Add(new CngProperty("Security Descr", security, (CngPropertyOptions)4));
        return new RSACng(CngKey.Create(CngAlgorithm.Rsa, name, parameters));
    }
}
