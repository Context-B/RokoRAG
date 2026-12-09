using RokoRAG.Setup;
using System.Security.Cryptography;
using System.Text.Json;

// Exercise the upgrade admission decision and the filesystem layout left after
// retrying rollback. The fixture owns all paths and requires no installed service.
internal static class UpgradeSpaceAcceptance
{
    internal static void Run(string directory)
    {
        const long gb = 1_000_000_000;
        try
        {
            UpgradeCoordinator.ReadTransaction("""{"Phase":"candidate","HasSnapshotInventory":true}""");
            throw new Exception("Setup accepted an unfinished disk-copy transaction.");
        }
        catch (InvalidDataException error) when (error.Message.Contains("setup version that started it")) { }
        var local = UpgradeCoordinator.PlanDrives(@"C:\", @"c:\", gb, 18 * gb, 11 * gb, 9 * gb, gb, 0,
            _ => 39_580_000_000).Single();
        if (local.Peak != 31 * gb || local.Peak > local.Available)
            throw new Exception("A single-drive upgrade counted recovery or temporary import space twice.");
        var split = UpgradeCoordinator.PlanDrives(@"C:\", @"D:\", gb, 18 * gb, 11 * gb, 9 * gb, gb, 0,
            root => root == @"C:\" ? 12 * gb : 20 * gb);
        if (split.Length != 2 || split[0].Peak != 30 * gb || split[1].Peak != 10 * gb)
            throw new Exception("An upgrade charged space to the wrong volume.");
        var staged = UpgradeCoordinator.PlanDrives(@"C:\", @"C:\", gb, 18 * gb, 0, 0, 0, 0, _ => 19 * gb).Single();
        if (staged.Peak != staged.Snapshot)
            throw new Exception("Already staged files or cached images consumed additional space.");
        var import = local with { Temporary = 25 * gb, Pulls = 2 * gb };
        if (import.Peak != 37 * gb || !(import with { Available = 30 * gb }).Report.Contains($"{7:N2} GB"))
            throw new Exception("The import peak or disk shortfall was incorrect.");

        string source = Directory.CreateDirectory(Path.Combine(directory, "snapshot")).FullName;
        string target = Directory.CreateDirectory(Path.Combine(directory, "live")).FullName;
        File.WriteAllText(Path.Combine(source, "disk"), "original disk contents");
        File.WriteAllText(Path.Combine(target, "disk"), "partial");
        File.WriteAllText(Path.Combine(target, "candidate-only"), "discard");
        // A sharing violation interrupts the direct copy after the candidate
        // has been discarded. Releasing the file simulates resuming Setup.
        using (File.Open(Path.Combine(source, "disk"), FileMode.Open, FileAccess.Read, FileShare.None))
        {
            try { RecoveryFiles.RestoreTree(source, target); throw new Exception("Expected copy interruption."); }
            catch (IOException) { }
        }
        if (File.Exists(Path.Combine(target, "candidate-only"))) throw new Exception("The copy never started.");
        for (int attempt = 0; attempt < 2; attempt++)
        {
            RecoveryFiles.RestoreTree(source, target);
            if (File.ReadAllText(Path.Combine(target, "disk")) != "original disk contents" ||
                File.Exists(Path.Combine(target, "candidate-only")) || Directory.GetDirectories(directory).Length != 2)
                throw new Exception("Rollback retained candidate files or consumed its recovery source.");
        }
        // Even a same-length damaged disk must fail verification before Setup
        // starts replacing any live files.
        string state = Directory.CreateDirectory(Path.Combine(directory, "state-snapshot")).FullName;
        string profile = Path.Combine(directory, "deployment.json");
        File.Move(Path.Combine(source, "disk"), Path.Combine(source, "volumes.json"));
        File.WriteAllText(Path.Combine(state, "storage.txt"), target);
        File.WriteAllText(profile, "{}");
        var inventory = new Dictionary<string, string>();
        foreach (var (name, path) in new[] { ("profile", profile), ("state/storage.txt", Path.Combine(state, "storage.txt")),
                     ("storage/volumes.json", Path.Combine(source, "volumes.json")) })
            inventory[name] = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path)));
        File.WriteAllText(profile + ".inventory", JsonSerializer.Serialize(inventory));
        UpgradeCoordinator.VerifySnapshot((state, source, profile));
        File.WriteAllText(Path.Combine(source, "volumes.json"), "modified disk contents");
        try { UpgradeCoordinator.VerifySnapshot((state, source, profile)); throw new Exception("Accepted corrupted snapshot."); }
        catch (InvalidDataException) { }
        Console.WriteLine("Verified upgrade peaks and repeatable in-place restore over a partial candidate.");
    }
}
