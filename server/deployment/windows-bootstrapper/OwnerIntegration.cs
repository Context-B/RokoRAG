using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;
using RokoRAG.Setup;

namespace RokoRAG.Bootstrap;

// Clean only this deployment's entries in the owner's hive, including after sign-out.
internal static class OwnerIntegration
{
    [DllImport("ntdll.dll")]
    static extern int NtQueryKey(SafeRegistryHandle key, int information, IntPtr buffer, int size, out int needed);

    static RegistryKey? Open(string mount, string relative)
    {
        string name = mount + @"\" + relative;
        var key = Registry.Users.OpenSubKey(name, true);
        if (key == null) return null;
        try
        {
            // User-writable registry links must never redirect elevated writes.
            const int keyNameInformation = 3;
            NtQueryKey(key.Handle, keyNameInformation, IntPtr.Zero, 0, out int needed);
            if (needed < 4 || needed > 65536) throw new IOException("Cannot verify registry path " + name);
            var buffer = Marshal.AllocHGlobal(needed);
            try
            {
                if (NtQueryKey(key.Handle, keyNameInformation, buffer, needed, out _) != 0 ||
                    !string.Equals(Marshal.PtrToStringUni(IntPtr.Add(buffer, 4), Marshal.ReadInt32(buffer) / 2),
                        @"\REGISTRY\USER\" + name, StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Unexpected registry path for " + name);
            }
            finally { Marshal.FreeHGlobal(buffer); }
            return key;
        }
        catch { key.Dispose(); throw; }
    }

    static void Reg(string arguments)
    {
        using var process = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "reg.exe"), arguments)
            { UseShellExecute = false, CreateNoWindow = true })!;
        process.WaitForExit();
        if (process.ExitCode != 0) throw new IOException("Windows could not open or release the installation owner's registry hive. Retry uninstall.");
    }

    internal static void Remove(string sid, string vendor)
    {
        string markers = Path.Combine(vendor, "setup", "added-trust");
        DeploymentPurge.Check(markers);
        var thumbs = Directory.Exists(markers) ? Directory.GetFiles(markers).Select(Path.GetFileName).ToArray() : Array.Empty<string>();
        if (thumbs.Any(t => t.Length != 40 || !t.All(Uri.IsHexDigit))) throw new IOException("Invalid certificate ownership record.");
        using var loaded = Registry.Users.OpenSubKey(sid);
        string mount = sid;
        if (loaded == null)
        {
            string hive = Path.GetFullPath(Path.Combine(vendor, @"..\..\..\NTUSER.DAT"));
            DeploymentPurge.Check(hive);
            try { _ = File.GetAttributes(hive); }
            catch (FileNotFoundException) { return; }
            catch (DirectoryNotFoundException) { return; }
            mount = "RokoRAG-Removal-" + Guid.NewGuid().ToString("N");
            Reg("load HKU\\" + mount + " \"" + hive + "\"");
        }
        try { RemoveEntries(mount, vendor, thumbs); }
        finally { if (loaded == null) Reg("unload HKU\\" + mount); }
    }

    internal static void RemoveEntries(string mount, string vendor, string[] thumbs)
    {
        using var run = Open(mount, @"Software\Microsoft\Windows\CurrentVersion\RunOnce");
        var command = run?.GetValue("RokoRAGSetup") as string;
        if (new[] { MaintenanceStop.Launcher, Path.Combine(vendor, "Programs", "RokoRAG.Setup.exe") }
            .Any(path => ElevatedLaunch.IsSetupRunOnce(command, path)))
            run!.DeleteValue("RokoRAGSetup", false);
        using var certificates = Open(mount, @"Software\Microsoft\SystemCertificates\Root\Certificates");
        foreach (var thumb in thumbs) certificates?.DeleteSubKey(thumb, false);
        const string product = @"Software\Context B\RokoRAG";
        using var settings = Open(mount, product);
        settings?.DeleteValue("PendingWslRestart", false);
        using var diagnostics = Open(mount, product + @"\Diagnostics");
        diagnostics?.DeleteValue("LastBundleLaunch", false);
        diagnostics?.DeleteValue("UninstalledNativeController", false);
        using var media = Open(mount, product + @"\ImageMedia");
        if (media != null)
            foreach (string name in media.GetValueNames().Where(n => Version.TryParse(n, out _))) media.DeleteValue(name);
        using var sources = Open(mount, product + @"\ImageSources");
        if (sources != null)
            foreach (string version in sources.GetSubKeyNames().Where(n => Version.TryParse(n, out _))) sources.DeleteSubKey(version, false);
    }
}
