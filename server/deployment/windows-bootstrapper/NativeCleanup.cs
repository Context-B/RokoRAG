using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.IO.Pipes;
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

    // Discovery only. The elevated helper verifies ownership before deletion.
    internal static bool RemnantsPresent()
    {
        using var service = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent");
        using var receipt = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Context B\RokoRAG\NativeOwnership");
        string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RokoRAG");
        return PackagePresent() || service != null || receipt != null || Directory.Exists(Path.Combine(root, "Native")) ||
            Directory.Exists(Path.Combine(root, "Native-Recovery")) ||
            Directory.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "RokoRAG", "WinAgent"));
    }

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

    internal static Guid SavedController(string? path = null)
    {
        path ??= Path.Combine(MaintenanceStop.Vendor, "deployments", "rokorag", "identity", "identity.json");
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

    internal static (int Code, string Message) Run(Guid controller, bool interactive, bool purge = false)
    {
        using var user = WindowsIdentity.GetCurrent();
        bool admin = new WindowsPrincipal(user).IsInRole(WindowsBuiltInRole.Administrator);
        if (!admin && !interactive) return (5, "Native remains installed. Open Setup interactively to approve machine-wide cleanup.");
        // Use only code embedded in this bundle, including for an older orphan.
        // The only arguments interpolated into PowerShell are Windows SID/GUID
        // values. Elevation never executes a script from the user's profile.
        string channel = "RokoRAG.NativeCleanup." + Guid.NewGuid().ToString("N");
        using var errors = new NamedPipeServerStream(channel, PipeDirection.In, 1,
            PipeTransmissionMode.Byte, PipeOptions.Asynchronous);
        var connection = errors.WaitForConnectionAsync();
        string script = "$ErrorActionPreference='Stop'\n$env:PSModulePath = Join-Path $PSHOME Modules\n" +
            "Add-Type -TypeDefinition @'\n" + Resource("RuntimeSecurity.cs") + "\n'@\n" +
            Resource("NativeUninstall.ps1") + "\n" + Resource("NativeConsumers.ps1") +
            $"\ntry {{ $result=Remove-LastNative '{user.User!.Value}' '{controller:D}' -Purge:${(purge ? "true" : "false")}; " +
            (purge ? "$key='HKLM:\\SOFTWARE\\Context B\\RokoRAG\\DeploymentRemoval'; if ($result -in 0,3010 -and (Test-Path -LiteralPath $key)) { Remove-Item -LiteralPath $key -ErrorAction Stop }; " : "") +
            "} catch { $cleanupError=$_.Exception.Message; $result=29 }\n" +
            "if ($cleanupError) { try { " +
            $"$p=[IO.Pipes.NamedPipeClientStream]::new('.', '{channel}', [IO.Pipes.PipeDirection]::Out," +
            "[IO.Pipes.PipeOptions]::None,[Security.Principal.TokenImpersonationLevel]::Identification);" +
            "$p.Connect(1500);$w=[IO.StreamWriter]::new($p);$w.Write($cleanupError.Substring(0,[Math]::Min(750,$cleanupError.Length)));$w.Dispose();$p.Dispose()" +
            " } catch {} };exit $result";
        // The embedded cleanup scripts exceed Windows' command line limit as
        // UTF-16 base64. Keep the elevated payload in memory at every stage.
        using var compressed = new MemoryStream();
        using (var zip = new GZipStream(compressed, CompressionMode.Compress, true))
        {
            var bytes = Encoding.UTF8.GetBytes(script);
            zip.Write(bytes, 0, bytes.Length);
        }
        script = "$bytes=[Convert]::FromBase64String('" + Convert.ToBase64String(compressed.ToArray()) +
            "');$stream=[IO.Compression.GzipStream]::new([IO.MemoryStream]::new($bytes),[IO.Compression.CompressionMode]::Decompress);" +
            "& ([ScriptBlock]::Create([IO.StreamReader]::new($stream).ReadToEnd()));exit $LASTEXITCODE";
        var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe"),
            // The loader contains only fixed PowerShell and a base64 literal.
            // Encoding it a second time can exceed CreateProcess's 32K limit.
            "-NoProfile -NonInteractive -Command \"" + script + "\"")
        { UseShellExecute = true, WorkingDirectory = Environment.SystemDirectory, Verb = admin ? "open" : "runas", WindowStyle = ProcessWindowStyle.Hidden };
        try
        {
            bool machineDeployment = MachineRemoval.Owner != null;
            using var process = Process.Start(info) ?? throw new IOException("Windows could not start Native cleanup.");
            process.WaitForExit();
            if (process.ExitCode == 0 && !machineDeployment) RecordController(Guid.Empty);
            var outcome = Outcome(process.ExitCode);
            // Only accept a diagnostic from the elevated helper we just ran.
            if (process.ExitCode != 0 && connection.IsCompleted && errors.IsConnected &&
                GetNamedPipeClientProcessId(errors.SafePipeHandle, out uint client) && client == process.Id)
                return (outcome.Code, outcome.Message + Environment.NewLine + new StreamReader(errors).ReadToEnd());
            return outcome;
        }
        catch (Win32Exception error) when (error.NativeErrorCode == 1223)
        { return (5, "Uninstall incomplete. Windows administrator approval for Native removal was cancelled."); }
    }

    [DllImport("kernel32.dll")]
    static extern bool GetNamedPipeClientProcessId(Microsoft.Win32.SafeHandles.SafePipeHandle pipe, out uint pid);

    internal static (int Code, string Message) Outcome(int result) => result switch
    {
        0 => (0, "The Native service and setup components have been removed. Installation-owned Native identity and keys were removed."),
        3010 => (3010, "Restart Windows to finish removing the Native setup components."),
        20 => (1603, "RokoRAG is already installed. Sign in to the owning Windows account to maintain or uninstall it."),
        22 => (1603, "Uninstall incomplete. Windows could not verify ownership or state of the installed Native service."),
        23 => (1603, "Uninstall incomplete. Native remains because the service could not confirm its active pairings."),
        24 => (1603, "Uninstall incomplete. Native remains because its pairing or provisioning record could not establish ownership by this deployment."),
        25 => (0, "Native was kept because the service is paired to a different deployment."),
        26 => (1603, "Uninstall incomplete. Native remains because Windows Installer could not verify the Native package identity."),
        27 => (1603, "Uninstall incomplete. Windows could not stop or remove the managed Native runtime."),
        28 => (1603, "Uninstall incomplete. The Native setup MSI is still registered."),
        30 => (1603, "Uninstall incomplete. The RokoRAGNativeAgent service remains."),
        31 => (1603, "Uninstall incomplete. The installed Native binaries remain."),
        32 => (1603, "Uninstall incomplete. The managed Native firewall rules remain."),
        33 => (1603, "Uninstall incomplete. The Native firewall scheduled task remains."),
        34 => (1603, "Uninstall incomplete. Another Windows profile contains RokoRAG setup files without a verified application registration. Check that installation before retrying."),
        35 => (1603, "Uninstall incomplete. The Native service could not verify removal of its runtime-account credentials and private keys. Update Native if it predates secret removal, then retry."),
        36 => (1603, "Uninstall incomplete. Check Native ownership and access under ProgramData\\RokoRAG\\WinAgent and Program Files\\RokoRAG\\Native-Recovery before retrying."),
        37 => (1603, "The Native service and packages were removed. Windows could not verify removal of credentials under the former service account."),
        _ => (1603, "Uninstall incomplete. Windows could not verify the machine-wide installation records.")
    };
}
