using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Integration regression: the installer must be able to explain an unhealthy
// service after terminating its session, without copying secrets from its logs.
string name = "readiness-test-" + Guid.NewGuid().ToString("N");
var directory = Directory.CreateTempSubdirectory(name);
var profile = new DeploymentProfile(name, directory.FullName, 4096, 2, new JsonObject());
var commands = new Commands(name);
var settings = new SessionSettings(name, directory.FullName) { MemorySizeInMB = profile.Memory, CpuCount = 2 };
try
{
    if (args is ["--installer-stop"])
    {
        // Exercise the confirmation boundary with a private event so this check
        // never signals an installed deployment or writes its recovery marker.
        using var worker = System.Diagnostics.Process.GetCurrentProcess();
        using var signal = new EventWaitHandle(false, EventResetMode.ManualReset);
        var status = new MaintenanceStop.WorkerStatus { WorkerPid = worker.Id, Stage = "images", ObservedUtc = DateTime.UtcNow };
        int records = 0;
        void Expect(bool accepted)
        {
            int previous = records;
            bool result = MaintenanceStop.SignalIfSafe(worker, status, signal, () => records++);
            if (result != accepted || signal.WaitOne(0) != accepted || records != previous + (accepted ? 1 : 0))
                throw new Exception("Installer signalled or recorded a different stop decision for " + status.Stage);
            signal.Reset();
        }
        Expect(true); // No active-release record is needed for an image pull.
        status.Stage = "migration";
        Expect(false);
        status.Stage = "ready";
        status.WorkerPid = worker.Id + 1;
        Expect(false); // Status now belongs to the successor.
        status.WorkerPid = null;
        Expect(true); // Legacy staged worker first identified through WSLC.
        status.Stage = "images";
        Expect(false);
        status.Stage = "ready";
        status.ObservedUtc = worker.StartTime.ToUniversalTime().AddSeconds(-1);
        Expect(false);
        using var exited = System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("cmd.exe", "/d /c exit 0")
            { UseShellExecute = false, CreateNoWindow = true })!;
        exited.WaitForExit();
        status.WorkerPid = exited.Id;
        status.ObservedUtc = DateTime.UtcNow;
        if (MaintenanceStop.SignalIfSafe(exited, status, signal, () => throw new Exception("Recorded an exited worker")) || signal.WaitOne(0))
            throw new Exception("A delayed confirmation signalled a successor.");
        Console.WriteLine("Verified staged, migrating, legacy, stale, and exited worker stop decisions.");
        return;
    }
    if (args is ["--migration-reconnect"])
    {
        MigrationEventAcceptance.Reconnect();
        return;
    }
    if (args is ["--deployment-wait"])
    {
        // Advance the service clock without starting Docker or waiting five real minutes.
        if (Runtime.PollContainer("early service", false,
                () => JsonNode.Parse("""{"Status":"running","Running":true,"Health":{"Status":"healthy"}}""")!,
                () => TimeSpan.FromSeconds(299), () => throw new Exception("Ready service kept waiting."),
                _ => throw new Exception("Ready service reported a warning.")) != null)
            throw new Exception("A ready service failed.");
        foreach (bool job in new[] { false, true })
        foreach (bool succeeds in new[] { false, true })
        {
            int seconds = 299;
            List<string> activity = [];
            JsonNode Inspect() => new JsonObject
            {
                ["Status"] = job && seconds > 300 ? "exited" : "running",
                ["Running"] = !job || seconds <= 300,
                ["ExitCode"] = succeeds ? 0 : 1,
                ["Health"] = job ? null : new JsonObject { ["Status"] = seconds <= 300 ? "starting" : succeeds ? "healthy" : "unhealthy" }
            };
            string? failure = Runtime.PollContainer("example replica 2", job, Inspect,
                () => TimeSpan.FromSeconds(seconds), () => seconds++, activity.Add);
            if (activity.Count != 2 || !activity[0].StartsWith("Waiting for example replica 2") ||
                !activity[1].Contains("example replica 2 is taking longer than usual. Elapsed: 5m 0s") ||
                !activity[1].Contains(job ? "Container state: running" : "Health: starting") ||
                (failure == null) != succeeds)
                throw new Exception("Slow-start warning or terminal outcome did not match the observed container.");
        }
        foreach (var expected in new[] { "candidate-ready", "ready" })
        {
            var elapsed = TimeSpan.Zero;
            SetupInstallation.Status Read() => elapsed < TimeSpan.FromMinutes(47) ? new("services") : new(expected);
            UpgradeCoordinator.MonitorReadiness(expected, Read, () => true, () => elapsed,
                _ => elapsed += TimeSpan.FromMinutes(1), null);
        }
        foreach (var terminal in new[] { "failed", "stopped" })
        {
            try
            {
                UpgradeCoordinator.MonitorReadiness("ready", () => new(terminal, Error: "Worker ended."),
                    () => false, () => TimeSpan.FromMinutes(47), _ => throw new Exception("Ignored worker exit."), null);
                throw new Exception("Reported a terminated worker as ready.");
            }
            catch (InvalidOperationException error) when (error.Message == "Worker ended.") { }
        }
        // Exercise replacement on a real Windows filesystem while the wizard holds its snapshot.
        var statusPath = Path.Combine(directory.FullName, "status.json");
        Installation.Write(statusPath, """{"Stage":"services"}""");
        Task publish;
        using (var snapshot = new StreamReader(new FileStream(statusPath, FileMode.Open, FileAccess.Read,
                   FileShare.Read | FileShare.Delete)))
        {
            publish = Task.Run(() => Installation.Write(statusPath, """{"Stage":"ready"}"""));
            await Task.WhenAny(publish, Task.Delay(150));
            if (JsonNode.Parse(snapshot.ReadToEnd())!["Stage"]!.ToString() != "services")
                throw new Exception("An open wizard reader lost its complete snapshot.");
        }
        await publish;
        if (JsonNode.Parse(File.ReadAllText(statusPath))!["Stage"]!.ToString() != "ready")
            throw new Exception("The worker did not publish the next complete snapshot.");
        int polls = 0;
        await SetupWindow.MonitorDeployment(
            () => ++polls == 1 ? throw new IOException("Status is being replaced.", unchecked((int)0x80070020)) : new("ready"),
            _ => throw new Exception("A sharing conflict was reported as deployment progress."), _ => Task.CompletedTask);
        if (polls != 2) throw new Exception("Setup did not resume polling after a sharing conflict.");
        const string reason = "Keycloak did not become ready.";
        foreach (string outcome in new[] { "ready", "failed" })
        {
            // Simulate a slow install and a subsequent service check past the former wizard deadline.
            var elapsed = TimeSpan.Zero;
            string? lastActivity = null;
            SetupInstallation.Status Read() => elapsed < TimeSpan.FromMinutes(46)
                ? new("images") : elapsed < TimeSpan.FromMinutes(47)
                ? new("services", Activity: "Checking Keycloak") : new(outcome, Error: outcome == "failed" ? reason : null);
            try
            {
                await SetupWindow.MonitorDeployment(Read, status => lastActivity = status.Activity, milliseconds =>
                {
                    elapsed += TimeSpan.FromMilliseconds(milliseconds);
                    return Task.CompletedTask;
                });
                if (outcome == "failed") throw new Exception("Worker failure was reported as success.");
            }
            catch (InvalidOperationException error) when (outcome == "failed" && error.Message == reason) { }
            if (lastActivity != "Checking Keycloak") throw new Exception("Progress stopped before the worker finished.");
        }
        Console.WriteLine("Verified progress, success, and worker failure beyond 45 minutes.");
        return;
    }
    if (args is ["--pull-progress"])
    {
        var acknowledged = Path.Combine(directory.FullName, "acknowledged-child");
        List<string> updates = [];
        // The child cannot finish until the consumer acknowledges both streams.
        // A buffered runner therefore fails the fixture's own deadline.
        string script = "[Console]::Out.Write(\"layer A`r\"); [Console]::Error.WriteLine('layer B'); " +
            "$limit=[DateTime]::UtcNow.AddSeconds(12); while (!(Test-Path -LiteralPath '" + acknowledged.Replace("'", "''") +
            "') -and [DateTime]::UtcNow -lt $limit) { Start-Sleep -Milliseconds 100 }; [Console]::Error.WriteLine('registry failure'); exit 8";
        try
        {
            Commands.RunPull("powershell", ["-NoProfile", "-NonInteractive", "-Command", script], "Pulling test image", update =>
            {
                updates.Add(update);
                if (update.Contains("layer A") && update.Contains("layer B") && !update.Contains("registry failure"))
                    File.WriteAllText(acknowledged, "");
            });
            throw new Exception("A failed registry pull reported success.");
        }
        catch (InvalidOperationException error) when (error.Message.Contains("registry failure") && error.Message.Contains("(8)")) { }
        if (!File.Exists(acknowledged) || updates.Any(update => !update.Contains("elapsed")))
            throw new Exception("Live pull activity did not reach the caller during the pause.");
        Console.WriteLine("Verified live layer output, elapsed time and registry errors.");
        return;
    }
    if (args is ["--live-image-pull", var image])
    {
        using var sandbox = new Session(settings);
        sandbox.Start();
        try
        {
            commands.Pull(image, "Pulling test image", Console.WriteLine);
            commands.Pull(image, "Checking cached test image", Console.WriteLine);
        }
        finally { commands.Wsl("system", "session", "terminate"); }
        return;
    }
    if (args is ["--setup-pages"] or ["--setup-pages", _])
    {
        SetupPageAcceptance.Run(directory.FullName, new IOException("Fixture service did not become ready."),
            args.Length == 2 ? JsonNode.Parse(File.ReadAllText(args[1]))!.AsObject() : null);
        return;
    }
    if (args is ["--uninstall"])
    {
        UninstallAcceptance.Run(directory.FullName);
        return;
    }
    if (args is ["--elevated-launch"])
    {
        ElevatedLaunchAcceptance.Run();
        return;
    }
    if (args is ["--acme-settings"])
    {
        AcmeSettingsAcceptance.Run(directory.FullName);
        return;
    }
    if (args is ["--upgrade-space"])
    {
        UpgradeSpaceAcceptance.Run(directory.FullName);
        return;
    }
    if (args is ["--measure-warm-review", var previousPayload, var targetPayload])
    {
        UpgradeSpaceAcceptance.MeasureWarmReview(previousPayload, targetPayload);
        return;
    }
    if (args is ["--measure-release-staging", var applicationFiles])
    {
        long bytes = RecoveryFiles.Files(new DirectoryInfo(applicationFiles)).Sum(file => file.Length);
        Console.WriteLine($"Release staging estimate before buffer: {bytes} bytes.");
        UpgradeSpaceAcceptance.Measure(directory.FullName, "Release staging", () =>
            RecoveryFiles.CopyTree(applicationFiles, Path.Combine(directory.FullName, "incoming")));
        return;
    }
    if (args is ["--settings"])
    {
        SettingsAcceptance.Run(directory.FullName);
        return;
    }
    if (args is ["--incomplete-recovery"] or ["--incomplete-recovery", _])
    {
        IncompleteRecoveryAcceptance.Run(name, directory.FullName, args.ElementAtOrDefault(1));
        return;
    }
    if (args is ["--volume-recovery", var archiveImage])
    {
        IncompleteRecoveryAcceptance.Run(name, directory.FullName, null, archiveImage);
        return;
    }
    using var session = new Session(settings);
    session.Start();
    if (args is ["--migration-events", var probeImage])
    {
        try { await MigrationEventAcceptance.Live(name, commands, probeImage); }
        finally { commands.Wsl("system", "session", "terminate"); }
        return;
    }
    if (args is ["--measure-image-upgrade", var catalog, var before, var after])
    {
        try
        {
            var manifest = JsonNode.Parse(File.ReadAllText(catalog))!.AsObject();
            void Acquire(string path, string phase)
            {
                var plan = JsonNode.Parse(File.ReadAllText(path))!.AsObject();
                UpgradeSpaceAcceptance.Measure(directory.FullName, phase, () =>
                    Installation.AcquireRegistryImages(commands, plan, manifest, null, (count, bytes) =>
                        Console.WriteLine($"{phase}: {count} missing images, {bytes} estimated bytes before buffer.")));
            }
            Acquire(before, "Baseline");
            Acquire(after, "Upgrade");
            Acquire(after, "Cached retry");
        }
        finally { commands.Wsl("system", "session", "terminate"); }
        return;
    }
    if (args is ["--registry-pull", var reference])
    {
        // Exercise the real installer acquisition path twice in an empty disposable session.
        var plan = new JsonObject { ["services"] = new JsonObject { ["probe"] = new JsonObject { ["image"] = reference } } };
        var manifest = new JsonObject { ["imageDelivery"] = "registry-v1", ["images"] = new JsonObject {
            ["probe"] = new JsonObject { ["default"] = new JsonObject { ["reference"] = reference, ["sizeBytes"] = 1 } } } };
        Installation.AcquireRegistryImages(commands, plan, manifest, Console.WriteLine);
        var firstId = (string?)plan["services"]!["probe"]!["labels"]!["rokorag.image.id"];
        if (string.IsNullOrEmpty(firstId)) throw new Exception("Missing verified WSLC image identity.");
        Installation.AcquireRegistryImages(commands, plan, manifest, Console.WriteLine);
        if ((string?)plan["services"]!["probe"]!["labels"]!["rokorag.image.id"] != firstId)
            throw new Exception("Cached image identity changed.");
        Console.WriteLine($"Verified registry pull and reuse: {reference}");
        commands.Wsl("system", "session", "terminate");
        return;
    }
    if (args is ["--backup-package", var requestFile])
    {
        try { BackupPackageAcceptance.Run(commands, requestFile); }
        finally { commands.Wsl("system", "session", "terminate"); }
        return;
    }
    if (args is ["--docling-release", var release])
    {
        DoclingAcceptance.Run(commands, profile, Path.GetFullPath(release));
        return;
    }
    try
    {
        commands.Wsl("pull", "busybox:1.36");
        // Exit code 137 alone cannot establish an OOM kill. Keep it separate
        // from the engine-reported flag and from a failed health check.
        commands.Wsl("create", "--name", "exit-test", "busybox:1.36", "sh", "-c", "exit 137");
        commands.Wsl("start", "exit-test");
        if (!SpinWait.SpinUntil(() => (string?)JsonNode.Parse(commands.Wsl("inspect", "exit-test"))![0]!["State"]!["Status"] == "exited",
            TimeSpan.FromSeconds(10))) throw new Exception("The fixture did not exit.");
        try
        {
            Runtime.WaitForContainer(profile, commands, "exit-test", false, null);
            throw new Exception("An exited service passed readiness.");
        }
        catch (ReadinessFailure exited) when (exited.Evidence is { Container: "exit-test", ContainerState: "exited",
            ExitCode: 137, Health: null } && exited.Evidence.OOMKilled != true) { }
        commands.Wsl("run", "-d", "--name", "docling-test", "--health-interval", "1s", "--health-retries", "1",
            "--health-cmd", "echo 'connection refused probe-secret'; exit 1",
            "busybox:1.36", "sh", "-c", "echo 'MemoryError log-secret' >&2; sleep 300");
        Runtime.WaitForContainer(profile, commands, "docling-test", false, null);
        throw new Exception("An unhealthy container passed readiness.");
    }
    catch (ReadinessFailure failure)
    {
        commands.Wsl("system", "session", "terminate");
        string report = Path.Combine(directory.FullName, "status.json");
        // Failure to reopen the profile must not lose the evidence from WSL.
        var doclingReference = "registry.example:5005/rokorag/docling@sha256:" + new string('a', 64);
        SetupInstallation.SaveReadinessFailure(report, Path.Combine(directory.FullName, "missing.json"), "Waiting for docling", failure,
            new() { ["docling"] = doclingReference });
        string json = File.ReadAllText(report);
        var status = JsonSerializer.Deserialize<SetupInstallation.Status>(json);
        var evidence = status?.Readiness;
        if (status?.Stage != "failed" || evidence is not { Health: "unhealthy", ProbeExitCode: 1, GuestCpus: 2,
            GuestMemoryKiB: > 0, RequestedMemoryMiB: 4096, ProbeFinishedAt: not null } ||
            evidence.ProbeOutput != "connection refused" || evidence.LogExcerpt != "MemoryError" ||
            status.ImageReferences?["docling"] != doclingReference || json.Contains("probe-secret") || json.Contains("log-secret"))
            throw new Exception("Unexpected persisted readiness evidence: " + json);
        Console.WriteLine($"Verified redacted health probe and logs after session shutdown. Guest reported {evidence.GuestMemoryKiB} KiB and {evidence.GuestCpus} CPUs.");
        SetupPageAcceptance.Run(directory.FullName, failure);
    }
}
finally
{
    directory.Delete(recursive: true);
}
