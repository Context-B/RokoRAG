using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using RokoRAG.Deploy;
using RokoRAG.Setup;

internal static class UninstallAcceptance
{
    internal static void Run(string temporary)
    {
        string root = Directory.CreateDirectory(Path.Combine(temporary, "setup")).FullName;
        string state = Directory.CreateDirectory(Path.Combine(temporary, "state")).FullName;
        string storage = Directory.CreateDirectory(Path.Combine(temporary, "storage", "rokorag")).FullName;
        string recoveryId = Guid.NewGuid().ToString("N");
        string snapshot = Directory.CreateDirectory(Path.Combine(root, "recovery", recoveryId, "state")).FullName;
        string recovery = Directory.CreateDirectory(Path.Combine(temporary, "storage", ".rokorag-recovery-" + recoveryId)).FullName;
        string backupDisk = Path.Combine(recovery, "storage.vhdx");
        // A user-selected storage parent may also contain ordinary documents
        // and recovery copies belonging to another deployment.
        string source = Path.Combine(temporary, "storage", "original.txt");
        string foreignDisk = Path.Combine(Directory.CreateDirectory(Path.Combine(temporary, "storage",
            ".rokorag-recovery-" + Guid.NewGuid().ToString("N"))).FullName, "storage.vhdx");
        File.WriteAllText(foreignDisk, "other");
        File.WriteAllText(source, "original");
        File.WriteAllText(backupDisk, "recovery");
        File.WriteAllText(Path.Combine(state, "storage.txt"), storage);
        File.WriteAllText(Path.Combine(snapshot, "storage.txt"), storage);
        string json = JsonSerializer.Serialize(new { stack = "rokorag", wsl_containers = new { storage_path = Path.GetDirectoryName(storage) } });
        File.WriteAllText(Path.Combine(root, "deployment.json"), json);
        File.WriteAllText(Path.Combine(Path.GetDirectoryName(snapshot)!, "deployment.json"), json);
        var profile = new DeploymentProfile("rokorag", Path.GetDirectoryName(storage)!, 2048, 2, new JsonObject());
        void InspectDisk(Action<Commands> action)
        {
            string name = "probe-" + Guid.NewGuid().ToString("N");
            using var session = new Session(new SessionSettings(name, storage) { MemorySizeInMB = 2048 });
            session.Start();
            var commands = new Commands(name);
            try { action(commands); } finally { commands.Wsl("system", "session", "terminate"); }
        }
        InspectDisk(commands =>
        {
            commands.Wsl("pull", "busybox:1.36");
            commands.Wsl("create", "--name", "owned", "--label", "rokorag.installation=rokorag", "busybox:1.36");
            commands.Wsl("create", "--name", "other", "--label", "rokorag.installation=other", "busybox:1.36");
            commands.Wsl("volume", "create", "saved-index");
            commands.Wsl("run", "--rm", "-v", "saved-index:/index", "busybox:1.36", "sh", "-c", "echo indexed-document >/index/record");
        });
        try { DeploymentUninstall.RemoveContainers(profile, storage, true); throw new Exception("Mixed ownership permitted data deletion."); }
        catch (IOException error) when (error.Message.Contains("outside this installation")) { }
        DeploymentUninstall.RemoveContainers(profile, storage, false);
        InspectDisk(commands =>
        {
            if (commands.Inspect("container", "owned") != null || commands.Inspect("container", "other") == null ||
                commands.Inspect("volume", "saved-index") == null) throw new Exception("Default uninstall removed the wrong resources.");
            if (commands.Wsl("run", "--rm", "-v", "saved-index:/index", "busybox:1.36", "cat", "/index/record") != "indexed-document")
                throw new Exception("Default uninstall lost the stored record.");
            commands.Wsl("remove", "-f", "other");
        });
        DeploymentUninstall.RemoveContainers(profile, storage, true);
        File.WriteAllText(Path.Combine(state, "storage.txt"), temporary);
        try { DeploymentUninstall.Review(root, state, storage); throw new Exception("Mismatched storage ownership was accepted."); }
        catch (IOException error) when (error.Message.Contains("verify ownership")) { }
        File.WriteAllText(Path.Combine(state, "storage.txt"), storage);
        var reviewed = DeploymentUninstall.Review(root, state, storage);
        if (!reviewed.Contains(backupDisk)) throw new Exception("The recovery disk was missing from the review.");
        DeploymentUninstall.DeleteReviewed(reviewed);
        if (reviewed.Any(path => File.Exists(path) || Directory.Exists(path)) ||
            File.ReadAllText(source) != "original" || File.ReadAllText(foreignDisk) != "other")
            throw new Exception("Data deletion did not match the review.");
        Console.WriteLine("Verified owned-container removal, volume retention, recovery-disk deletion and source preservation.");
    }
}
