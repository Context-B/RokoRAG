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
    internal const int NoDeployment = 1168; // ERROR_NOT_FOUND: only package or Native cleanup remains.
    internal const string Record = @"SOFTWARE\Context B\RokoRAG\DeploymentRemoval";
    internal static string? Owner => Registry.GetValue(@"HKEY_LOCAL_MACHINE\" + Record, "AccountSid", null) as string
        ?? MaintenanceStop.DeploymentSid;

    internal static int Launch(bool exports, bool interactive)
    {
        using var caller = WindowsIdentity.GetCurrent();
        if (Owner == null && !string.Equals(MaintenanceStop.Vendor, DefaultVendor(caller.User!.Value), StringComparison.OrdinalIgnoreCase))
            throw new IOException("Cannot verify the legacy installation's redirected profile directory: " + MaintenanceStop.Vendor);
        var info = new ProcessStartInfo(Application.ExecutablePath,
            "--purge-machine-deployment " + (exports ? "exports" : "keep") + (interactive ? " review " : " quiet ") + Process.GetCurrentProcess().Id)
        { UseShellExecute = true, Verb = "runas", WorkingDirectory = Environment.SystemDirectory };
        if (!interactive && !ElevatedLaunch.IsAdministrator())
            throw new UnauthorizedAccessException("Unattended removal requires an elevated administrator.");
        using var process = Process.Start(info) ?? throw new IOException("Windows could not start deployment removal.");
        process.WaitForExit();
        return process.ExitCode;
    }

    internal static int Run(bool exports, bool interactive, int requester)
    {
        if (!ElevatedLaunch.IsAdministrator()) return 5;
        try
        {
            using var gate = new System.Threading.Mutex(false, @"Global\ContextB.RokoRAG.DeploymentPurge");
            try { if (!gate.WaitOne(0)) throw new IOException("Another deployment removal is running."); }
            catch (System.Threading.AbandonedMutexException) { /* Resume from the protected removal record. */ }
            try { return Remove(exports, interactive, LauncherLocks.InitiatingAccount(requester)); }
            finally { gate.ReleaseMutex(); }
        }
        catch (OperationCanceledException) { return 1602; }
        catch (Exception error)
        {
            if (interactive) MessageBox.Show(error.Message, "Deployment removal incomplete", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1603;
        }
    }

    static int Remove(bool exports, bool interactive, string initiatingSid)
    {
        using var saved = Registry.LocalMachine.OpenSubKey(Record);
        string? receiptOwner = saved?.GetValue("AccountSid") as string;
        string? installedOwner = MaintenanceStop.DeploymentSid;
        if (receiptOwner != null && installedOwner != null && receiptOwner != installedOwner)
            throw new IOException($"The removal record belongs to {receiptOwner}, but the installed package belongs to {installedOwner}.");
        var registered = receiptOwner ?? installedOwner;
        var owner = new SecurityIdentifier(registered ?? initiatingSid);
        if (saved?.GetValue("Cleaned") is int cleaned && cleaned == 1) return 0;
        string vendor = saved?.GetValue("Vendor") as string ?? DefaultVendor(owner.Value);
        string setup = Path.Combine(vendor, "setup"), state = Path.Combine(vendor, "deployments", "rokorag");
        if (!new DriveInfo(Path.GetPathRoot(vendor)).IsReady) throw new IOException("Reconnect the deployment owner's profile drive.");
        using var profiles = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList");
        foreach (string sid in profiles!.GetSubKeyNames().Where(sid => sid != owner.Value))
        {
            using var other = profiles.OpenSubKey(sid);
            if (!(other?.GetValue("ProfileImagePath") is string path)) continue;
            string otherVendor = Path.Combine(path, "AppData", "Local", "RokoRAG");
            if (string.Equals(vendor, otherVendor, StringComparison.OrdinalIgnoreCase))
                throw new IOException("The installation profile path has been reassigned to another account.");
            if (registered == null && HasLegacyDeployment(otherVendor))
                throw new IOException("A legacy RokoRAG installation exists in " + otherVendor + ". Verify its owner before uninstalling.");
        }
        if (registered == null && !HasLegacyDeployment(vendor)) return NoDeployment;
        var disks = DiscoverDisks(vendor, saved?.GetValue("Disk") as string,
            saved?.GetValue("DiskDirectories") as string[] ?? Array.Empty<string>(), interactive ? ChooseLegacyDisk : null);
        if (interactive && MessageBox.Show("Remove the RokoRAG deployment for " + owner.Value + "?\n\n" +
            string.Join("\n", new[] { setup, state }.Concat(disks)) + "\n\nExported backups will be " +
            (exports ? "removed." : "kept."), "Review deployment removal", MessageBoxButtons.OKCancel,
            MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK) return 1602;
        using var record = Registry.LocalMachine.CreateSubKey(Record);
        record.SetValue("AccountSid", owner.Value);
        record.SetValue("Vendor", vendor);
        record.SetValue("Disk", disks[0]);
        record.SetValue("DiskDirectories", disks);
        if (record.GetValue("Controller") == null)
        {
            var identity = Path.Combine(state, "identity", "identity.json");
            DeploymentPurge.Check(identity);
            var controller = NativeCleanup.SavedController(identity);
            if (controller != Guid.Empty) record.SetValue("Controller", controller.ToString("D"));
        }
        record.SetValue("Removing", 1);
        Stop(owner.Value);
        VerifyReleased(setup, disks);
        OwnerIntegration.Remove(owner.Value, vendor);
        RemoveStartup(owner.Value);
        RemoveFiles(vendor, disks, exports);
        record.SetValue("Cleaned", 1);
        return 0;
    }

    static string DefaultVendor(string sid)
    {
        var profile = Registry.GetValue(@"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\" + sid,
            "ProfileImagePath", null) as string ?? throw new IOException("Cannot locate the installation profile for " + sid);
        return Path.Combine(profile, "AppData", "Local", "RokoRAG");
    }

    internal static bool HasLegacyDeployment(string vendor) =>
        Directory.Exists(Path.Combine(vendor, "setup")) || Directory.Exists(Path.Combine(vendor, "deployments", "rokorag")) ||
        File.Exists(Path.Combine(vendor, "wsl", "rokorag", "storage.vhdx")) || File.Exists(Path.Combine(vendor, "wsl", "rokorag", "swap.vhdx")) ||
        File.Exists(Path.Combine(vendor, "Programs", "RokoRAG.Setup.exe"));

    static string? ChooseLegacyDisk()
    {
        using var picker = new FolderBrowserDialog { Description = "Select the existing RokoRAG WSLC disk directory to verify legacy storage.", ShowNewFolderButton = false };
        return picker.ShowDialog() == DialogResult.OK ? picker.SelectedPath : null;
    }

    internal static string[] DiscoverDisks(string vendor, string? registeredDisk, string[] previous, Func<string?>? chooseDisk)
    {
        string setup = Path.Combine(vendor, "setup"), state = Path.Combine(vendor, "deployments", "rokorag");
        DeploymentPurge.Check(vendor);
        string defaultDisk = Path.Combine(vendor, "wsl", "rokorag");
        string profile = Path.Combine(setup, "deployment.json"), storage = Path.Combine(state, "storage.txt");
        string approved = registeredDisk ?? defaultDisk;
        var locator = DiskLocator(storage, profile);
        if (locator != null && !new DriveInfo(Path.GetPathRoot(locator)).IsReady) throw new IOException("Reconnect the storage drive for " + locator);
        if (locator != null && !string.Equals(approved, locator, StringComparison.OrdinalIgnoreCase))
        {
            // Never import an elevated deletion target from a writable profile. For
            // legacy custom storage require the administrator to independently select it.
            if (registeredDisk != null || chooseDisk == null) throw new IOException($"Cannot verify {locator} against the approved disk {approved}.");
            string selected = chooseDisk() ?? throw new OperationCanceledException();
            if (!string.Equals(selected, Path.GetFullPath(locator), StringComparison.OrdinalIgnoreCase) ||
                !string.Equals(Path.GetFileName(selected), "rokorag", StringComparison.OrdinalIgnoreCase))
                throw new IOException("The selected folder does not match the legacy deployment.");
            approved = selected;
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
        disks = disks.Concat(previous).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        foreach (var disk in disks)
        {
            if (!new DriveInfo(Path.GetPathRoot(disk)).IsReady) throw new IOException("Reconnect the storage drive for " + disk);
            DeploymentPurge.Check(disk);
        }
        return disks.ToArray();
    }

    internal static void VerifyReleased(string setup, string[] disks)
    {
        // Refuse a partial teardown while setup is updating or a WSLC disk is attached.
        foreach (var path in new[] { Path.Combine(setup, "update.lock"), Path.Combine(setup, "start.lock") }
            .Concat(disks.SelectMany(d => new[] { Path.Combine(d, "storage.vhdx"), Path.Combine(d, "swap.vhdx") })))
        {
            DeploymentPurge.Check(path);
            if (File.Exists(path)) { using var released = File.Open(path, FileMode.Open, FileAccess.Read, FileShare.None); }
        }
    }

    internal static void RemoveFiles(string vendor, string[] disks, bool exports)
    {
        string setup = Path.Combine(vendor, "setup"), state = Path.Combine(vendor, "deployments", "rokorag");
        foreach (var disk in disks)
        {
            foreach (var file in new[] {"storage.vhdx","swap.vhdx"})
                OwnedRemoval.Delete(Path.Combine(disk,file), false);
            OwnedRemoval.DeleteEmptyDirectory(disk);
        }
        OwnedRemoval.Delete(state, true, exports ? null : Path.Combine(state,"backup-exports"));
        OwnedRemoval.Delete(setup, true);
        foreach (var directory in new[] { Path.GetDirectoryName(state), Path.Combine(vendor, "wsl"),
            Path.Combine(vendor, "Programs"), vendor }) OwnedRemoval.DeleteEmptyDirectory(directory!);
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
                throw new IOException($"The disk record {storage} identifies {disk}, but {profile} identifies {configured}.");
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
