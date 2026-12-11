using RokoRAG.Setup;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

// Exercise the upgrade admission decision and the filesystem layout left after
// retrying rollback. The fixture owns all paths and requires no installed service.
internal static class UpgradeSpaceAcceptance
{
    // Sample host free space while WSLC grows its VHDX and Windows writes backup files.
    internal static void Measure(string path, string phase, Action work)
    {
        var drive = new DriveInfo(Path.GetPathRoot(path)!);
        long start = drive.AvailableFreeSpace, minimum = start;
        using var stop = new ManualResetEvent(false);
        var sampler = Task.Run(() =>
        {
            while (!stop.WaitOne(100)) minimum = Math.Min(minimum, drive.AvailableFreeSpace);
        });
        try { work(); }
        finally
        {
            stop.Set();
            sampler.GetAwaiter().GetResult();
            Console.WriteLine($"{phase}: {drive.Name} started with {start} bytes free, observed peak growth {start - Math.Min(minimum, drive.AvailableFreeSpace)} bytes.");
        }
    }

    internal static void Run(string directory)
    {
        const long gb = 1_000_000_000;
        string cpu = "parser@sha256:" + new string('1', 64), gpu = "parser@sha256:" + new string('2', 64);
        string audio = "audio@sha256:" + new string('3', 64), alias = "mirror/" + gpu;
        var manifest = new JsonObject { ["images"] = new JsonObject {
            ["parser"] = new JsonObject { ["cpu"] = Entry(cpu, gb), ["gpu"] = Entry(gpu, 2 * gb) },
            ["audio"] = new JsonObject { ["gpu"] = Entry(audio, 3 * gb) } } };
        static JsonObject Entry(string reference, long size) => new() { ["reference"] = reference, ["sizeBytes"] = size };
        foreach (var (selected, cachedRefs, count, bytes) in new (string[], string[], int, long)[] {
            ([cpu], [cpu], 0, 0), ([gpu, alias, audio], [cpu], 2, 5 * gb),
            ([gpu, alias, audio], [alias], 1, 3 * gb), ([gpu, audio], [audio, gpu], 0, 0) })
        {
            var images = Installation.ResolveRegistryImages(selected, r => cachedRefs.Contains(r) ? "verified-id" : null);
            var missing = images.Values.Where(i => i.Id == null).Select(i => i.Reference).ToArray();
            if (missing.Length != count || Installation.MissingImageBytes(missing, manifest) != bytes)
                throw new Exception("Unexpected disk charge for selected or cached image digests.");
        }
        manifest["images"]!["audio"]!["gpu"]!.AsObject().Remove("sizeBytes");
        try { Installation.MissingImageBytes([audio], manifest); throw new Exception("Accepted a missing image size."); }
        catch (InvalidDataException error) when (error.Message.Contains(audio)) { }
        var run = new UpgradeCoordinator.IndexRun("folder-job/2", "Docs · full index (running)");
        if (UpgradeCoordinator.ReviewRuns([], _ => throw new Exception("Asked for consent with no jobs.")).Length != 0)
            throw new Exception("An idle deployment reported approved runs.");
        try
        {
            UpgradeCoordinator.ReviewRuns([run], _ => false);
            throw new Exception("Going back authorized cancellation.");
        }
        catch (OperationCanceledException) { }
        if (!UpgradeCoordinator.ReviewRuns([run], message => message.Contains(run.Description)).SequenceEqual([run.Key]))
            throw new Exception("Confirmation did not identify the exact run being stopped.");
        string queueListing = """
            [{"name":"rokorag.files.0","messages_ready":1045,"messages_unacknowledged":0,"consumers":0},
             {"name":"rokorag.files.1","messages_ready":0,"messages_unacknowledged":1,"consumers":0},
             {"name":"rokorag.scans","messages_ready":0,"messages_unacknowledged":0,"consumers":1}]
            """;
        if (!UpgradeCoordinator.UnreleasedIndexQueues(queueListing).SequenceEqual(["rokorag.files.1", "rokorag.scans"]))
            throw new Exception("Maintenance did not distinguish queued work from outstanding deliveries and consumers.");
        try
        {
            UpgradeCoordinator.ReadTransaction("""{"Phase":"candidate","HasSnapshotInventory":true}""");
            throw new Exception("Setup accepted an unfinished disk-copy transaction.");
        }
        catch (InvalidDataException error) when (error.Message.Contains("setup version that started it")) { }
        var local = UpgradeCoordinator.PlanDrives(@"C:\", @"c:\", gb, 18 * gb, 11 * gb, 2, 9 * gb,
            _ => 41 * gb).Single();
        if (local.Peak != local.Available || local.Report.Contains("Free another") || !local.Report.Contains("2 missing images"))
            throw new Exception("Staging, rollback, pulls and the shared-drive buffer must fit at exact equality.");
        if (!(local with { Available = local.Peak - 1 }).Report.Contains("Free another"))
            throw new Exception("A one-byte shortfall was accepted.");
        var split = UpgradeCoordinator.PlanDrives(@"C:\", @"D:\", gb, 18 * gb, 11 * gb, 2, 9 * gb,
            _ => 40 * gb);
        if (split.Length != 2 || split[0].Peak != 32 * gb || split[1].Peak != 11 * gb || split[0].MissingImages != 0)
            throw new Exception("The upgrade charged storage or a buffer to the wrong drive.");
        var cached = UpgradeCoordinator.PlanDrives(@"C:\", @"C:\", gb, 18 * gb, 0, 0, 0, _ => 21 * gb).Single();
        if (cached.Peak != cached.Snapshot + 2 * gb)
            throw new Exception("Already staged files or cached images consumed additional space.");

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
