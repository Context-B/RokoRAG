using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Principal;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using RokoRAG.Setup;

namespace RokoRAG.Bootstrap;

internal static class MachineRemoval
{
    internal const string Record = @"SOFTWARE\Context B\RokoRAG\DeploymentRemoval";
    internal static string? Owner => Registry.GetValue(@"HKEY_LOCAL_MACHINE\" + Record, "AccountSid", null) as string
        ?? MaintenanceStop.DeploymentSid;

    internal static int Launch(bool exports, bool interactive)
    {
        var info = new ProcessStartInfo(Application.ExecutablePath,
            "--purge-machine-deployment " + (exports ? "exports" : "keep") + (interactive ? " review" : " quiet"))
        { UseShellExecute = true, Verb = "runas", WorkingDirectory = Environment.SystemDirectory };
        if (!interactive && !ElevatedLaunch.IsAdministrator())
            throw new UnauthorizedAccessException("Unattended removal requires an elevated administrator.");
        using var process = Process.Start(info) ?? throw new IOException("Windows could not start deployment removal.");
        process.WaitForExit();
        return process.ExitCode;
    }

    internal static int Run(bool exports, bool interactive)
    {
        if (!ElevatedLaunch.IsAdministrator()) return 5;
        try
        {
            using var gate = new System.Threading.Mutex(false, @"Global\ContextB.RokoRAG.DeploymentPurge");
            try { if (!gate.WaitOne(0)) throw new IOException("Another deployment removal is running."); }
            catch (System.Threading.AbandonedMutexException) { /* Resume from the protected removal record. */ }
            try { return Remove(exports, interactive); }
            finally { gate.ReleaseMutex(); }
        }
        catch (Exception error)
        {
            if (interactive) MessageBox.Show(error.Message, "Deployment removal incomplete", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1603;
        }
    }

    static int Remove(bool exports, bool interactive)
    {
        var owner = new SecurityIdentifier(Owner ?? throw new IOException("Missing machine deployment owner."));
        using var record = Registry.LocalMachine.CreateSubKey(Record);
        if (record.GetValue("Cleaned") is int cleaned && cleaned == 1) return 0;
        var userProfile = Registry.GetValue(@"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\" + owner.Value,
            "ProfileImagePath", null) as string;
        string vendor = record.GetValue("Vendor") as string ?? Path.Combine(
            userProfile ?? throw new IOException("Cannot locate the installation owner's profile."), "AppData", "Local", "RokoRAG");
        string setup = Path.Combine(vendor, "setup"), state = Path.Combine(vendor, "deployments", "rokorag");
        if (!new DriveInfo(Path.GetPathRoot(vendor)).IsReady) throw new IOException("Reconnect the deployment owner's profile drive.");
        using var profiles = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList");
        foreach (string sid in profiles!.GetSubKeyNames().Where(sid => sid != owner.Value))
        {
            using var other = profiles.OpenSubKey(sid);
            if (other?.GetValue("ProfileImagePath") is string path && string.Equals(vendor,
                Path.Combine(path, "AppData", "Local", "RokoRAG"), StringComparison.OrdinalIgnoreCase))
                throw new IOException("The installation profile path has been reassigned to another account.");
        }
        DeploymentPurge.Check(vendor);
        string defaultDisk = Path.Combine(vendor, "wsl", "rokorag");
        string profile = Path.Combine(setup, "deployment.json"), storage = Path.Combine(state, "storage.txt");
        string approved = record.GetValue("Disk") as string ?? defaultDisk;
        var locator = DiskLocator(storage, profile);
        if (locator != null && !string.Equals(approved, locator, StringComparison.OrdinalIgnoreCase))
        {
            // Never import an elevated deletion target from a writable profile. For
            // legacy custom storage require the administrator to independently select it.
            if (record.GetValue("Disk") != null || !interactive) throw new IOException("Cannot verify custom storage against machine registration.");
            using var picker = new FolderBrowserDialog { Description = "Select the existing RokoRAG WSLC disk directory to verify legacy storage.", ShowNewFolderButton = false };
            if (picker.ShowDialog() != DialogResult.OK) return 1602;
            if (!string.Equals(picker.SelectedPath, Path.GetFullPath(locator), StringComparison.OrdinalIgnoreCase) ||
                !string.Equals(Path.GetFileName(picker.SelectedPath), "rokorag", StringComparison.OrdinalIgnoreCase))
                throw new IOException("The selected folder does not match the legacy deployment.");
            approved = picker.SelectedPath;
        }
        var disks = new List<string> { approved, defaultDisk };
        string recovery = Path.Combine(setup, "recovery");
        DeploymentPurge.Check(recovery);
        if (Directory.Exists(recovery))
            foreach (var entry in Directory.GetDirectories(recovery))
            {
                if (!Guid.TryParseExact(Path.GetFileName(entry), "N", out var id)) continue;
                var original = DiskLocator(Path.Combine(entry, "state", "storage.txt"), Path.Combine(entry, "deployment.json"));
                if (original == null) continue;
                if (!string.Equals(original, approved, StringComparison.OrdinalIgnoreCase) &&
                    !string.Equals(original, defaultDisk, StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Cannot verify the storage directory for recovery copy " + entry);
                disks.Add(Path.Combine(Path.GetDirectoryName(original)!, ".rokorag-recovery-" + id.ToString("N")));
            }
        var previous = record.GetValue("DiskDirectories") as string[] ?? Array.Empty<string>();
        disks = disks.Concat(previous).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        foreach (var disk in disks)
        {
            if (!new DriveInfo(Path.GetPathRoot(disk)).IsReady) throw new IOException("Reconnect the storage drive for " + disk);
            DeploymentPurge.Check(disk);
        }
        if (interactive && MessageBox.Show("Remove the RokoRAG deployment for " + owner.Value + "?\n\n" +
            string.Join("\n", new[] { setup, state }.Concat(disks)) + "\n\nExported backups will be " +
            (exports ? "removed." : "kept."), "Review deployment removal", MessageBoxButtons.OKCancel,
            MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK) return 1602;
        record.SetValue("AccountSid", owner.Value);
        record.SetValue("Vendor", vendor);
        record.SetValue("Disk", approved);
        record.SetValue("DiskDirectories", disks.ToArray());
        if (record.GetValue("Controller") == null)
        {
            var identity = Path.Combine(state, "identity", "identity.json");
            DeploymentPurge.Check(identity);
            var controller = NativeCleanup.SavedController(identity);
            if (controller != Guid.Empty) record.SetValue("Controller", controller.ToString("D"));
        }
        record.SetValue("Removing", 1);
        Stop(owner.Value);
        // Refuse a partial teardown while setup is updating or a WSLC disk is attached.
        foreach (var path in new[] { Path.Combine(setup, "update.lock"), Path.Combine(setup, "start.lock") }
            .Concat(disks.SelectMany(d => new[] { Path.Combine(d, "storage.vhdx"), Path.Combine(d, "swap.vhdx") })))
        {
            DeploymentPurge.Check(path);
            if (File.Exists(path)) { using var released = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.None); }
        }
        OwnerIntegration.Remove(owner.Value, vendor);
        foreach (var disk in disks)
        {
            foreach (var file in new[] {"storage.vhdx","swap.vhdx"})
                OwnedRemoval.Delete(Path.Combine(disk,file), false);
            OwnedRemoval.DeleteEmptyDirectory(disk);
        }
        RemoveStartup(owner.Value);
        OwnedRemoval.Delete(state, true, exports ? null : Path.Combine(state,"backup-exports"));
        OwnedRemoval.Delete(setup, true);
        foreach (var directory in new[] { Path.GetDirectoryName(state), Path.GetDirectoryName(defaultDisk),
            Path.Combine(vendor, "Programs"), vendor }) OwnedRemoval.DeleteEmptyDirectory(directory!);
        record.SetValue("Cleaned", 1);
        return 0;
    }

    static string? DiskLocator(string storage, string profile)
    {
        DeploymentPurge.Check(storage);
        DeploymentPurge.Check(profile);
        string? disk = File.Exists(storage) ? File.ReadAllText(storage) : null;
        if (File.Exists(profile))
        {
            var data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(profile));
            if (!Equals(data["stack"], "rokorag")) throw new IOException("Unrecognized deployment profile.");
            string configured = Path.Combine((string)((Dictionary<string, object>)data["wsl_containers"])["storage_path"], "rokorag");
            if (disk != null && !string.Equals(configured, disk, StringComparison.OrdinalIgnoreCase))
                throw new IOException("The deployment profile and disk record disagree. Check " + storage);
            disk = configured;
        }
        if (disk != null && (disk.Length < 3 || !char.IsLetter(disk[0]) || disk[1] != ':' || disk[2] != '\\' ||
            !string.Equals(Path.GetFullPath(disk), disk, StringComparison.OrdinalIgnoreCase) ||
            !string.Equals(Path.GetFileName(disk), "rokorag", StringComparison.OrdinalIgnoreCase)))
            throw new IOException("Invalid deployment disk location in " + storage);
        return disk;
    }

    static void Stop(string sid)
    {
        // The host keeps this global event alive until WSLC has released its resources.
        using var signal = System.Threading.EventWaitHandle.TryOpenExisting(@"Global\RokoRAG." + sid + ".uninstall",
            System.Security.AccessControl.EventWaitHandleRights.Modify, out var handle) ? handle : null;
        if (signal == null)
        {
            using var account = WindowsIdentity.GetCurrent();
            if (account.User?.Value == sid && MaintenanceStop.Running()) MaintenanceStop.Stop(true);
            return;
        }
        signal.Set();
        signal.Dispose();
        var timer = Stopwatch.StartNew();
        while (System.Threading.EventWaitHandle.TryOpenExisting(@"Global\RokoRAG." + sid + ".uninstall",
            System.Security.AccessControl.EventWaitHandleRights.Modify, out var existing))
        {
            existing.Dispose();
            if (timer.Elapsed > TimeSpan.FromMinutes(5)) throw new IOException("The deployment is still stopping. Retry removal.");
            System.Threading.Thread.Sleep(300);
        }
    }

    static void RemoveStartup(string sid)
    {
        dynamic scheduler = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service", true)!)!;
        scheduler.Connect();
        dynamic folder = scheduler.GetFolder("\\");
        string name = "RokoRAG Start (" + sid + ")";
        try
        {
            if ((string)folder.GetTask(name).Definition.RegistrationInfo.Description ==
                "RokoRAG installer: start the evaluation installation at sign-in") folder.DeleteTask(name, 0);
        }
        catch (Exception e) when (e.HResult == unchecked((int)0x80070002)) { }
    }
}
