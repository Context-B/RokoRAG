using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using RokoRAG.Setup;

namespace RokoRAG.Bootstrap;

internal static class NativeCleanup
{
    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern uint MsiEnumRelatedProducts(string upgradeCode, uint reserved, uint index, StringBuilder code);

    internal static bool PackagePresent() =>
        MsiEnumRelatedProducts("{705130C3-394C-4F44-A3E3-027B6A4A322B}", 0, 0, new StringBuilder(39)) == 0;

    // Different users' standalone bundles must not race a last-consumer check
    // with registration of the incoming per-user MSI. Related children share
    // the outer Burn operation and never take this lock.
    internal static Mutex Acquire()
    {
        const string name = @"Global\ContextB.RokoRAG.NativeMaintenance";
        const MutexRights access = MutexRights.Modify | MutexRights.Synchronize;
        var acl = new MutexSecurity();
        acl.AddAccessRule(new MutexAccessRule(new SecurityIdentifier(WellKnownSidType.AuthenticatedUserSid, null),
            access, AccessControlType.Allow));
        Mutex mutex;
        try { mutex = new Mutex(false, name, out _, acl); }
        catch (UnauthorizedAccessException) { mutex = Mutex.OpenExisting(name, access); }
        try { if (mutex.WaitOne(0)) return mutex; }
        catch (AbandonedMutexException) { return mutex; }
        mutex.Dispose();
        throw new IOException("Another Windows account is changing RokoRAG. Retry when its installer finishes.");
    }

    internal static Guid SavedController()
    {
        string path = Path.Combine(MaintenanceStop.Vendor, "deployments", "rokorag", "identity", "identity.json");
        try
        {
            var record = new JavaScriptSerializer().Deserialize<System.Collections.Generic.Dictionary<string,object>>(File.ReadAllText(path));
            if (record != null && (!record.TryGetValue("pending", out var pending) || pending == null) &&
                record.TryGetValue("controller_id", out var id) && Guid.TryParse(id as string, out var controller)) return controller;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or InvalidOperationException) { }
        return Guid.Empty;
    }

    // A data purge can remove identity.json before the separate UAC prompt.
    // Cache only the public controller identifier. A retry still requires the
    // explicit recovery button and repeats all machine-side ownership checks.
    const string EvidenceKey = @"Software\Context B\RokoRAG\Diagnostics";
    const string EvidenceValue = "UninstalledNativeController";
    internal static void RecordController(Guid controller)
    {
        using var key = Registry.CurrentUser.CreateSubKey(EvidenceKey);
        if (controller == Guid.Empty) key.DeleteValue(EvidenceValue, false);
        else key.SetValue(EvidenceValue, controller.ToString("D"));
    }

    internal static Guid OrphanController()
    {
        var current = SavedController();
        if (current != Guid.Empty) return current;
        using var key = Registry.CurrentUser.OpenSubKey(EvidenceKey);
        return Guid.TryParse(key?.GetValue(EvidenceValue) as string, out var saved) ? saved : Guid.Empty;
    }

    static string Resource(string name)
    {
        using var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream(name)!);
        return reader.ReadToEnd();
    }

    internal static (int Code, string Message) Run(Guid controller, bool interactive)
    {
        using var user = WindowsIdentity.GetCurrent();
        bool admin = new WindowsPrincipal(user).IsInRole(WindowsBuiltInRole.Administrator);
        if (!admin && !interactive) return (5, "Native remains installed. Open Setup interactively to approve machine-wide cleanup.");
        // Use only code embedded in this bundle, including for an older orphan.
        // The only arguments interpolated into PowerShell are Windows SID/GUID
        // values. Elevation never executes a script from the user's profile.
        string script = "$ErrorActionPreference='Stop'\n$env:PSModulePath = Join-Path $PSHOME Modules\n" +
            Resource("NativeUninstall.ps1") + "\n" + Resource("NativeConsumers.ps1") +
            $"\ntry {{ exit (Remove-LastNative '{user.User!.Value}' '{controller:D}') }} catch {{ exit 29 }}";
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe"),
            "-NoProfile -NonInteractive -EncodedCommand " + Convert.ToBase64String(Encoding.Unicode.GetBytes(script)))
        { UseShellExecute = true, WorkingDirectory = Environment.SystemDirectory, Verb = admin ? "open" : "runas", WindowStyle = ProcessWindowStyle.Hidden };
        try
        {
            using var process = Process.Start(info) ?? throw new IOException("Windows could not start Native cleanup.");
            process.WaitForExit();
            if (process.ExitCode is 0 or 3010) RecordController(Guid.Empty);
            return Outcome(process.ExitCode);
        }
        catch (Win32Exception error) when (error.NativeErrorCode == 1223)
        { return (5, "Native remains installed because Windows administrator approval was cancelled. Reopen Setup to retry."); }
    }

    internal static (int Code, string Message) Outcome(int result) => result switch
    {
        0 => (0, "The Native service and setup components have been removed. Native identity and private keys were preserved."),
        3010 => (3010, "Restart Windows to finish removing the Native setup components."),
        20 => (0, "Native was kept because another Windows installation of RokoRAG is present."),
        21 => (0, "Native was kept because this PC has a separately installed Native release or configuration."),
        22 => (0, "Native was kept because its service ownership or running state could not be verified."),
        23 => (0, "Native was kept because the service could not confirm its active pairings."),
        24 => (0, "Native was kept because its pairing or provisioning record could not establish ownership by this deployment."),
        25 => (0, "Native was kept because the service is paired to a different deployment."),
        26 => (0, "Native was kept because Windows Installer could not verify the Native package identity."),
        27 => (1603, "Windows could not finish removing the managed Native service, firewall settings, or binaries. Reopen Setup to retry."),
        28 => (1603, "Windows could not remove the Native setup MSI. Reopen Setup to retry."),
        _ => (1603, "Native cleanup could not verify machine-wide installation records. Reopen Setup to retry.")
    };
}
