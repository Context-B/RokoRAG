using System;
using System.IO;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32;

namespace RokoRAG.Bootstrap;

// Called under the cross-session maintenance mutex, before staging a new deployment.
internal static class MachineInstallation
{
    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern uint MsiEnumRelatedProducts(string upgradeCode, uint reserved, uint index, StringBuilder product);

    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern uint MsiGetProductInfo(string product, string property, StringBuilder value, ref uint length);

    static List<Guid> ApplicationProducts()
    {
        var products = new List<Guid>();
        for (uint i = 0; ; i++)
        {
            var code = new StringBuilder(39);
            uint status = MsiEnumRelatedProducts("{AC1099CD-D32D-47E7-ADA5-D44B21128F2A}", 0, i, code);
            if (status == 259) return products; // ERROR_NO_MORE_ITEMS ends MSI enumeration.
            if (status != 0) throw new Win32Exception((int)status);
            products.Add(Guid.Parse(code.ToString()));
        }
    }

    internal static bool HasApplication() => ApplicationProducts().Count != 0;

    // MajorUpgrade only removes products in the same MSI context. Retire the
    // previous user's binaries after Burn has installed their machine replacement.
    internal static void RetireLegacyLauncher()
    {
        foreach (var code in ApplicationProducts())
        {
            uint length = 2;
            var assignment = new StringBuilder((int)length);
            uint result = MsiGetProductInfo(code.ToString("B"), "AssignmentType", assignment, ref length);
            if (result != 0) throw new Win32Exception((int)result);
            if (assignment.ToString() != "0") continue;
            using var removal = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "msiexec.exe"),
                $"/x {code:B} /qn /norestart") { UseShellExecute = false, CreateNoWindow = true })!;
            removal.WaitForExit();
            if (removal.ExitCode is not (0 or 1605 or 3010))
                throw new Win32Exception(removal.ExitCode, "Could not retire the previous per-user launcher. Retry Setup.");
        }
    }

    // Burn normally removes these. Older standalone MSI installs can lack a bundle registration.
    internal static bool RemoveRemainingApplication()
    {
        bool reboot = false;
        foreach (var code in ApplicationProducts())
        {
            using var process = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "msiexec.exe"),
                $"/x {code:B} /qn /norestart") { UseShellExecute = false, CreateNoWindow = true })!;
            process.WaitForExit();
            if (process.ExitCode == 3010) reboot = true;
            else if (process.ExitCode != 0 && process.ExitCode != 1605) throw new Win32Exception(process.ExitCode, $"Could not remove application MSI {code:B} (status {process.ExitCode}).");
        }
        if (!reboot && HasApplication()) throw new IOException("The RokoRAG application MSI remains registered.");
        return reboot;
    }

    internal static void CheckAccount()
    {
        if (RokoRAG.Setup.MaintenanceStop.Removing) throw new IOException("Finish the pending RokoRAG uninstall before installing.");
        using var user = WindowsIdentity.GetCurrent();
        string sid = user.User!.Value;
        using var owner = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Context B\RokoRAG\Installer");
        if (owner?.GetValue("AccountSid") is string installedSid && installedSid.Length != 0 && installedSid != sid)
            throw new IOException($"RokoRAG is already installed for {installedSid}. Use that account for maintenance or choose Uninstall with administrator approval.");

        // Older installers wrote no machine owner marker. Check their profile layout.
        var conflicts = new List<string>();
        using var profiles = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList");
        foreach (string other in profiles!.GetSubKeyNames())
        {
            if (other == sid) continue;
            using var key = profiles.OpenSubKey(other);
            if (!(key?.GetValue("ProfileImagePath") is string profile)) continue;
            string vendor = Path.Combine(profile, "AppData", "Local", "RokoRAG");
            if (File.Exists(Path.Combine(vendor, "Programs", "RokoRAG.Setup.exe")) ||
                File.Exists(Path.Combine(vendor, "setup", "deployment.json")))
                conflicts.Add(profile);
        }
        if (conflicts.Count != 0)
            throw new IOException("Existing RokoRAG installation found in another Windows profile: " +
                string.Join(", ", conflicts) + ". Resolve the existing deployment before continuing.");
    }
}
