using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using Microsoft.Win32;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// Operates on this Windows user's installer-managed WSLC deployment. The
// bootstrapper holds the update/start locks until package removal completes.
internal static class DeploymentUninstall
{
    internal static void Run(string mode)
    {
        if (mode is not ("review" or "delete-data") ||
            !Console.IsInputRedirected || !Console.IsOutputRedirected ||
            !MaintenanceStop.OperationInProgress() || MaintenanceStop.Running())
            throw new InvalidOperationException("Close the deployment and start Uninstall from Windows Installed Apps.");
        string root = MaintenanceStop.Root;
        string state = Path.Combine(MaintenanceStop.Vendor, "deployments", SetupInstallation.Name);
        var profile = File.Exists(SetupInstallation.ProfilePath) ? DeploymentProfile.Read(SetupInstallation.ProfilePath) : null;
        if (profile != null && profile.Name != SetupInstallation.Name) throw new InvalidDataException($"Unrecognized installer deployment in {SetupInstallation.ProfilePath}.");
        // A failed fresh setup may have encountered a separate deployment with
        // this name. Its directories are not uninstall targets without a profile.
        if (profile == null) ClearInactiveState(state, inspectOnly: true);
        string disk = Path.Combine(profile?.Storage ?? SetupInstallation.DefaultStorage, SetupInstallation.Name);
        var targets = Review(root, state, disk);
        if (mode == "review") { Console.WriteLine(JsonSerializer.Serialize(targets)); return; }
        var reviewed = JsonSerializer.Deserialize<string[]>(Console.In.ReadToEnd());
        if (reviewed == null || !targets.SequenceEqual(reviewed, StringComparer.OrdinalIgnoreCase))
            throw new IOException("The uninstall targets changed. Review them again.");
        string activeDisk = Path.Combine(disk, "storage.vhdx");
        if (targets.Contains(activeDisk, StringComparer.OrdinalIgnoreCase))
        {
            if (profile == null) throw new IOException($"Cannot verify {activeDisk} without {SetupInstallation.ProfilePath}.");
            try { RemoveContainers(profile, disk); }
            catch (Exception error) { throw new IOException($"Cannot clean {activeDisk}: {error.Message}", error); }
        }
        SetupInstallation.SetStartAtSignIn(false);
        SetupInstallation.CompleteRestart(Registry.CurrentUser);
        // Setup can also queue itself once after prerequisite installation.
        // Leave any entry with a different executable or arguments untouched.
        using var runOnce = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true);
        string? queued = runOnce?.GetValue("RokoRAGSetup") as string;
        if (ElevatedLaunch.IsSetupRunOnce(queued, MaintenanceStop.Launcher))
            runOnce!.DeleteValue("RokoRAGSetup", false);
        SetupInstallation.RemoveAddedTrust();
        // Keep ownership records for a retry if a worker still holds its lock.
        var records = new[] { Path.Combine(state, "storage.txt"), SetupInstallation.ProfilePath };
        DeleteReviewed(targets.Except(records, StringComparer.OrdinalIgnoreCase).ToArray());
        ClearInactiveState(state, keepStorageRecord: true);
        foreach (string target in targets.Where(p => Path.GetExtension(p).Equals(".vhdx", StringComparison.OrdinalIgnoreCase)))
            RemoveEmpty(Path.GetDirectoryName(target)!);
        RemoveEmpty(disk);
        if (profile?.Storage == SetupInstallation.DefaultStorage) RemoveEmpty(profile.Storage);
        RemoveEmpty(Path.Combine(root, "recovery"));
        DeleteReviewed(targets.Intersect(records, StringComparer.OrdinalIgnoreCase).ToArray());
        RemoveEmpty(state);
        RemoveEmpty(Path.GetDirectoryName(state)!);
    }

    internal static void RemoveContainers(DeploymentProfile profile, string disk)
    {
        // Open the verified disk under a private session name. An unrelated
        // foreground WSLC session with the profile's name must never be used.
        string sessionName = "uninstall-" + Guid.NewGuid().ToString("N");
        var settings = new SessionSettings(sessionName, disk)
        { MemorySizeInMB = profile.Memory, EnableGpu = profile.UsesGpu, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint count) settings.CpuCount = count;
        using var session = new Session(settings);
        session.Start();
        var commands = new Commands(sessionName);
        try
        {
            var owned = new List<string>();
            foreach (string id in commands.Wsl("container", "list", "--all", "-q").Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
            {
                var container = JsonNode.Parse(commands.Wsl("container", "inspect", id))![0]!;
                if ((string?)container["Config"]?["Labels"]?["rokorag.installation"] == profile.Name)
                    owned.Add(id);
                else throw new IOException($"The disk contains a container outside this installation ({id}). Local data was kept.");
            }
            foreach (string id in owned) commands.Wsl("remove", "-f", id);
        }
        finally { commands.Wsl("system", "session", "terminate"); }
    }

    internal static string[] Review(string root, string state, string disk)
    {
        var targets = new List<string>();
        void Add(string path)
        {
            CheckPath(path);
            if (File.Exists(path) || Directory.Exists(path)) targets.Add(path);
        }
        void Disks(string directory)
        {
            // A disconnected custom data drive must not look like a successful deletion.
            if (!new DriveInfo(Path.GetPathRoot(directory)!).IsReady)
                throw new IOException($"Cannot verify disks in {directory}. Reconnect the storage drive and retry.");
            // The storage parent may be on a user-selected drive. Only the
            // known WSLC disk files belong to Setup, never their parent tree.
            foreach (string name in new[] { "storage.vhdx", "swap.vhdx" })
            {
                string file = Path.Combine(directory, name);
                if (Directory.Exists(file)) throw new IOException($"Expected a WSLC disk file at {file}.");
                Add(file);
            }
        }
        static void MatchStorage(string marker, string expected)
        {
            CheckPath(marker);
            if (!File.Exists(marker) || !string.Equals(Path.GetFullPath(File.ReadAllText(marker)), Path.GetFullPath(expected), StringComparison.OrdinalIgnoreCase))
                throw new IOException($"Cannot verify ownership of {expected} using {marker}.");
        }
        CheckPath(disk);
        Disks(disk);
        string storageMarker = Path.Combine(state, "storage.txt");
        if (targets.Count != 0 || File.Exists(storageMarker)) MatchStorage(storageMarker, disk);
        string recovery = Path.Combine(root, "recovery");
        CheckPath(recovery);
        if (Directory.Exists(recovery))
        {
            foreach (string snapshot in Directory.GetDirectories(recovery).Order(StringComparer.OrdinalIgnoreCase))
            {
                string id = Path.GetFileName(snapshot);
                if (!Guid.TryParseExact(id, "N", out _)) continue;
                string marker = Path.Combine(snapshot, "state", "storage.txt");
                CheckPath(marker);
                string savedProfile = Path.Combine(snapshot, "deployment.json");
                CheckPath(savedProfile);
                var saved = JsonNode.Parse(File.ReadAllText(savedProfile));
                string? parent = (string?)saved?["wsl_containers"]?["storage_path"];
                if ((string?)saved?["stack"] != SetupInstallation.Name || parent == null ||
                    !Path.IsPathFullyQualified(parent) || parent.StartsWith(@"\\", StringComparison.Ordinal))
                    throw new IOException($"Invalid recovery storage record in {savedProfile}.");
                string original = Path.Combine(parent, SetupInstallation.Name);
                int beforeDisks = targets.Count;
                Disks(Path.Combine(Path.GetDirectoryName(original)!, ".rokorag-recovery-" + id));
                // After a partial removal the saved state may be gone. Require its
                // ownership marker whenever there is still a recovery disk to delete.
                if (targets.Count > beforeDisks || File.Exists(marker)) MatchStorage(marker, original);
                Add(snapshot);
            }
        }
        // External backups and arbitrary files alongside the runtime remain
        // user-owned. Keep the storage record and deployment profile until last.
        foreach (string name in new[] { "configs", "identity", "identity-maintenance", "ingress", "secrets", "images.json", "runtime.json" })
            Add(Path.Combine(state, name));
        foreach (string name in new[] { "manager.sqlite3", "manager.sqlite3-shm", "manager.sqlite3-wal", "manager.sqlite3-journal", "smtp-password", "service.lock" })
        {
            string path = Path.Combine(state, "backup-exports", name);
            if (Directory.Exists(path)) throw new IOException($"Expected a backup-worker file at {path}.");
            Add(path);
        }
        foreach (string name in new[] { "releases", "ready", "active-release.json", "status.json", "resume.json",
            "last-incomplete-candidate.json", "replacement-backup.json" })
            Add(Path.Combine(root, name));
        Add(Path.Combine(state, "storage.txt"));
        Add(Path.Combine(root, "deployment.json"));
        return targets.ToArray();
    }

    internal static void CheckPath(string path)
    {
        for (string? part = Path.GetFullPath(path); part != null; part = Path.GetDirectoryName(part))
        {
            try
            {
                if ((File.GetAttributes(part) & FileAttributes.ReparsePoint) != 0)
                    throw new IOException($"Cannot remove a linked uninstall target: {part}");
            }
            catch (FileNotFoundException) { }
            catch (DirectoryNotFoundException) { }
        }
    }

    static void RemoveEmpty(string path)
    {
        CheckPath(path);
        if (Directory.Exists(path) && !Directory.EnumerateFileSystemEntries(path).Any())
            Directory.Delete(path);
    }

    // Older uninstallers left idle worker leases and the empty export control
    // directory. Only these exact remnants (and inert user exports) are reusable.
    internal static void ClearInactiveState(string state, bool keepStorageRecord = false, bool inspectOnly = false)
    {
        CheckPath(state);
        if (!Directory.Exists(state)) return;
        var locks = new List<FileStream>();
        string exports = Path.Combine(state, "backup-exports");
        string control = Path.Combine(exports, "control");
        try
        {
            foreach (string path in Directory.GetFileSystemEntries(state))
            {
                CheckPath(path);
                if (keepStorageRecord && path == Path.Combine(state, "storage.txt")) continue;
                if (path == exports && Directory.Exists(exports))
                {
                    foreach (string child in Directory.GetFileSystemEntries(exports))
                    {
                        CheckPath(child);
                        if (File.Exists(child) && child.EndsWith(".age", StringComparison.OrdinalIgnoreCase)) continue;
                        if (child == control && Directory.Exists(control) && !Directory.EnumerateFileSystemEntries(control).Any()) continue;
                        throw new IOException($"Unrecognized backup state at {child}. Review it before proceeding.");
                    }
                    continue;
                }
                if (!File.Exists(path) || Path.GetFileName(path) is not ("apply.lock" or "backup-worker.lock"))
                    throw new IOException($"Existing deployment state at {path}. Review it before proceeding.");
                // Deny other readers and writers while allowing unlink by this process.
                var lease = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Delete);
                locks.Add(lease);
                if (lease.Length != 0) throw new IOException($"Unexpected data in deployment lock {path}.");
            }
            if (inspectOnly) return;
            foreach (var lease in locks) File.Delete(lease.Name);
        }
        finally { foreach (var lease in locks) lease.Dispose(); }
        RemoveEmpty(control);
        RemoveEmpty(exports);
        RemoveEmpty(state);
    }

    internal static void DeleteReviewed(string[] targets)
    {
        void Visit(string path, bool delete)
        {
            CheckPath(path);
            if (Directory.Exists(path))
            {
                // Keep the saved profile available for re-review if deletion of a
                // different child fails partway through a recovery snapshot.
                foreach (string child in Directory.GetFileSystemEntries(path)
                    .OrderBy(child => Path.GetFileName(child).Equals("deployment.json", StringComparison.OrdinalIgnoreCase)))
                    Visit(child, delete);
                if (delete) Directory.Delete(path);
            }
            else if (delete) File.Delete(path);
        }
        // A junction inside a saved release must fail review before the first
        // disk is removed. Recheck while deleting and never follow links.
        foreach (string target in targets) Visit(target, false);
        foreach (string target in targets) Visit(target, true);
        foreach (string target in targets)
        {
            // Exists() also returns false on access errors. Only a missing path proves removal.
            try { _ = File.GetAttributes(target); }
            catch (FileNotFoundException) { continue; }
            catch (DirectoryNotFoundException) { continue; }
            throw new IOException($"Uninstall did not remove {target}. Close any process using it and retry.");
        }
    }
}
