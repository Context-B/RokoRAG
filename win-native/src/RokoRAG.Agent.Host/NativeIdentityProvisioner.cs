using System.Runtime.Versioning;
using System.Security.AccessControl;
using System.Security.Principal;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Management;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Host;

[SupportedOSPlatform("windows")]
public static class NativeIdentityProvisioner
{
    public static void Run(string directory, string runtimeSid, AuditTrail? audit = null)
    {
        using var caller = WindowsIdentity.GetCurrent();
        if (!new WindowsPrincipal(caller).IsInRole(WindowsBuiltInRole.Administrator))
            throw new UnauthorizedAccessException("Machine identity provisioning requires elevated setup.");
        var account = new SecurityIdentifier(runtimeSid);
        var target = new DirectoryInfo(directory);
        if (target.Exists && (target.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Identity directory cannot be a link.");
        var administrators = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        string accountMarker = Path.Combine(directory, "provisioned-runtime-sid");
        if (target.Exists && !account.Equals(target.GetAccessControl().GetOwner(typeof(SecurityIdentifier))) &&
            !(administrators.Equals(target.GetAccessControl().GetOwner(typeof(SecurityIdentifier))) &&
              File.Exists(accountMarker) && File.ReadAllText(accountMarker) == runtimeSid))
            throw new UnauthorizedAccessException("Existing identity belongs to another runtime account.");
        Directory.CreateDirectory(Path.GetDirectoryName(directory)!);
        var security = new DirectorySecurity();
        // Administrators can assign their own group without SeRestorePrivilege.
        // At first service start the intended account takes ownership of itself.
        security.SetOwner(target.Exists ? target.GetAccessControl().GetOwner(typeof(SecurityIdentifier))
            ?? throw new UnauthorizedAccessException("Cannot determine identity directory owner.") : administrators);
        security.SetAccessRuleProtection(true, false);
        foreach (var sid in new[] { account, new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
                     new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null) }.Distinct())
            security.AddAccessRule(new FileSystemAccessRule(sid, FileSystemRights.FullControl,
                InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        if (target.Exists) target.SetAccessControl(security); else target.Create(security);
        File.WriteAllText(accountMarker, runtimeSid);
        using var runtime = new FileStream(Path.Combine(directory, "runtime.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        using var trust = new NativeTrustAuthority(directory, (name, create) => MachineTrustKeys.Open(name, create, account),
            authorizeIncompleteInitialization: () =>
            {
                Console.WriteLine("An earlier start left a lock but no trust state or initialization journal.");
                Console.WriteLine("If this was an established identity, restore its state instead. Continuing creates a new identity and requires new pairing.");
                Console.Write("For a failed first initialization, type INITIALIZE NEW IDENTITY: ");
                return !Console.IsInputRedirected && Console.ReadLine() == "INITIALIZE NEW IDENTITY";
            }, audit: audit);
        Console.WriteLine("Native machine identity provisioned for the selected service account.");
    }
}
