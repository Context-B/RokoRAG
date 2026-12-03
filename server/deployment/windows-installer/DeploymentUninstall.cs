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
        if (mode is not ("review" or "containers" or "delete-data") ||
            !Console.IsInputRedirected || !Console.IsOutputRedirected ||
            !MaintenanceStop.OperationInProgress() || MaintenanceStop.Running())
            throw new InvalidOperationException("Close the deployment and start Uninstall from Windows Installed Apps.");
        string root = MaintenanceStop.Root;
        string state = Path.Combine(MaintenanceStop.Vendor, "deployments", SetupInstallation.Name);
        var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
        if (profile.Name != SetupInstallation.Name) throw new InvalidDataException("Unrecognized installer deployment.");
        string disk = Path.Combine(profile.Storage, profile.Name);
        var targets = Review(root, state, disk);
        if (mode == "review") { Console.WriteLine(JsonSerializer.Serialize(targets)); return; }
        var reviewed = JsonSerializer.Deserialize<string[]>(Console.In.ReadToEnd());
        if (reviewed == null || !targets.SequenceEqual(reviewed, StringComparer.OrdinalIgnoreCase))
            throw new IOException("The uninstall targets changed. Review them again.");
        bool purge = mode == "delete-data";
        if (File.Exists(Path.Combine(disk, "storage.vhdx"))) RemoveContainers(profile, disk, purge);
        SetupInstallation.SetStartAtSignIn(false);
        // Setup can also queue itself once after prerequisite installation.
        // Leave any entry with a different executable or arguments untouched.
        using var runOnce = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true);
        string? queued = runOnce?.GetValue("RokoRAGSetup") as string;
        if (string.Equals(queued, $"\"{MaintenanceStop.Launcher}\"", StringComparison.OrdinalIgnoreCase))
            runOnce!.DeleteValue("RokoRAGSetup", false);
        if (!purge) return;
        DeleteReviewed(targets);
    }

    internal static void RemoveContainers(DeploymentProfile profile, string disk, bool purge)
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
                else if (purge) throw new IOException($"The disk contains a container outside this installation ({id}). Local data was kept.");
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
        if (File.Exists(Path.Combine(disk, "storage.vhdx")) || File.Exists(Path.Combine(disk, "swap.vhdx")))
        { MatchStorage(Path.Combine(state, "storage.txt"), disk); Disks(disk); }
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
                MatchStorage(marker, original);
                Disks(Path.Combine(Path.GetDirectoryName(original)!, ".rokorag-recovery-" + id));
                Add(snapshot);
            }
        }
        // External backups and arbitrary files alongside the runtime remain
        // user-owned. Keep the storage record and deployment profile until last.
        foreach (string name in new[] { "configs", "identity", "identity-maintenance", "ingress", "secrets", "images.json", "runtime.json" })
            Add(Path.Combine(state, name));
        foreach (string name in new[] { "releases", "ready", "active-release.json", "status.json", "resume.json",
            "last-incomplete-candidate.json", "replacement-backup.json" })
            Add(Path.Combine(root, name));
        Add(Path.Combine(state, "storage.txt"));
        Add(Path.Combine(root, "deployment.json"));
        return targets.ToArray();
    }

    static void CheckPath(string path)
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

    internal static void DeleteReviewed(string[] targets)
    {
        void Visit(string path, bool delete)
        {
            CheckPath(path);
            if (Directory.Exists(path))
            {
                foreach (string child in Directory.GetFileSystemEntries(path)) Visit(child, delete);
                if (delete) Directory.Delete(path);
            }
            else if (delete) File.Delete(path);
        }
        // A junction inside a saved release must fail review before the first
        // disk is removed. Recheck while deleting and never follow links.
        foreach (string target in targets) Visit(target, false);
        foreach (string target in targets) Visit(target, true);
    }
}
