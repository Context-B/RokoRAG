using System.Runtime.Versioning;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.Json;
using RokoRAG.Agent.Management;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Host;

[SupportedOSPlatform("windows")]
public static class NativeIdentityReset
{
    public static void Run(string identityDirectory, AuditTrail audit)
    {
        using var identity = WindowsIdentity.GetCurrent();
        if (!new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
            throw new UnauthorizedAccessException("Native identity reset requires Administrator.");
        string path = Path.Combine(identityDirectory, "native-trust-v2.json");
        if (!File.Exists(path)) throw new InvalidOperationException("No protocol 2 identity exists at the configured location.");
        // These leases also prevent resetting a running Native instance.
        using var runtime = new FileStream(Path.Combine(identityDirectory, "runtime.lock"), FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        using var trustLease = new FileStream(path + ".lock", FileMode.Open, FileAccess.ReadWrite, FileShare.None);
        var state = JsonSerializer.Deserialize<NativeTrustAuthority.State>(File.ReadAllBytes(path), NativeTrustAuthority.Json)
            ?? throw new InvalidDataException("Invalid identity state; refusing automatic reset.");
        var names = state.Issuers.Select(i => i.Key).Append(state.RootKey).Append(state.ServingKey).Distinct().ToArray();
        if (names.Any(n => !n.StartsWith($"RokoRAG.CA.{state.Instance:N}.", StringComparison.Ordinal)))
            throw new InvalidDataException("Identity key namespace mismatch; no keys were deleted.");
        Console.WriteLine("This permanently revokes this Native identity and all pairings. Application data and provider credentials are preserved.");
        Console.Write("Type RESET NATIVE IDENTITY to continue: ");
        if (Console.ReadLine() != "RESET NATIVE IDENTITY") return;
        audit.InstanceId = state.Instance;
        using var actor = audit.As(new AuditActor("windows-sid", identity.User?.Value));
        using var operation = audit.Begin(AuditAction.IdentityReset, state.Instance.ToString("D"), revocation: true);
        foreach (var name in names)
            if (CngKey.Exists(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey))
            {
                using var key = CngKey.Open(name, CngProvider.MicrosoftSoftwareKeyStorageProvider, CngKeyOpenOptions.MachineKey);
                key.Delete();
            }
        foreach (var directory in new[] { identityDirectory, Path.Combine(identityDirectory, "claude"), Path.Combine(identityDirectory, "direct") })
        {
            File.Delete(Path.Combine(directory, "chat-deployment.json"));
            File.Delete(Path.Combine(directory, "chat-grant.v1"));
            File.Delete(Path.Combine(directory, "chat-grant.v1.connections"));
        }
        File.Delete(path);
        File.Delete(path + ".initialized");
        File.Delete(path + ".initializing");
        trustLease.Dispose();
        File.Delete(path + ".lock");
        operation.Complete();
        if (!audit.Available) Console.Error.WriteLine("Identity reset completed, but Windows audit recording could not be confirmed.");
        Console.WriteLine("Start Native to initialize a new identity, then create a new pairing code. Reuse the existing Docker data volumes.");
    }
}
