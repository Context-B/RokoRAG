using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// A real database and a second service volume expose rollback that restores
// configuration but loses pre-migration data or service-owned files.
internal static class IncompleteRecoveryAcceptance
{
    internal static void Run(string name, string directory, string? release, string archiveImage = "postgres:16")
    {
        string disk = Path.Combine(directory, "disk"), state = Path.Combine(directory, "state");
        Directory.CreateDirectory(disk);
        Directory.CreateDirectory(state);
        string profilePath = Path.Combine(directory, "profile"), statusPath = Path.Combine(directory, "status");
        string copy = Path.Combine(directory, "snapshot"), volume = name + "-database";
        Directory.CreateDirectory(copy);
        var settings = new SessionSettings(name, disk) { CpuCount = 2, MemorySizeInMB = 4096 };
        var commands = new Commands(name);
        string serviceVolume = name + "-settings";
        string worker = name + "-indexing-worker";
        string workerId;
        var definition = JsonNode.Parse("""{"image":"postgres:16","entrypoint":["/bin/sleep"],"command":["infinity"],"environment":{},"networks":["app"]}""")!;
        var servicePlan = new JsonObject { ["services"] = new JsonObject {
            ["indexing-worker"] = definition.DeepClone(), ["traefik"] = definition.DeepClone() } };
        string settingsFile(string script) => commands.Wsl("run", "--rm", "--network", "none",
            "-v", serviceVolume + ":/settings", "--entrypoint", "/bin/sh", "postgres:16", "-ec", script);
        var profile = new DeploymentProfile(name, disk, 4096, 2, new());
        const string old = "C65240EDFB0C5944CD67A8D481B4977771C77CEC30320BE3321537DD4CD91D9D";
        // The image uses a temporary socket-only postmaster while initializing.
        // TCP readiness observes the final server that will own the volume.
        string sql(string query) => commands.Wsl("exec", "database", "psql", "-h", "127.0.0.1", "-U", "postgres", "-At", "-v", "ON_ERROR_STOP=1", "-c", query);
        void WaitForSql()
        {
            for (int i = 0; i < 60; i++)
            {
                try { if (sql("SELECT 1") == "1") return; }
                catch (InvalidOperationException) { }
                Thread.Sleep(1000);
            }
            throw new TimeoutException("The disposable PostgreSQL instance did not start.");
        }
        using (var session = new Session(settings))
        {
            session.Start();
            commands.Wsl("volume", "create", "--label", $"rokorag.installation={name}", volume);
            commands.Wsl("volume", "create", "--label", $"rokorag.installation={name}", serviceVolume);
            settingsFile("echo original > /settings/identity");
            commands.Wsl("network", "create", name + "-app");
            var priorRuntime = new Runtime(profile, session, commands, servicePlan, state, (_, _) => "");
            priorRuntime.PublishIngress();
            workerId = (string)commands.Inspect("container", worker)!["Id"]!;
            commands.Wsl("run", "-d", "--name", "database", "--network", "none", "-v", $"{volume}:/var/lib/postgresql/data",
                "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16");
            WaitForSql();
            sql("CREATE TABLE marker (value text); INSERT INTO marker VALUES ('original')");
            var info = commands.Inspect("volume", volume)!;
            var ledger = new JsonObject { ["database"] = volume, ["databaseCreated"] = (string?)info["CreatedAt"],
                ["id"] = Guid.NewGuid().ToString(), ["migration"] = old };
            var stack = new JsonObject { ["volumes"] = new JsonObject { ["postgres_data"] = new JsonObject { ["name"] = volume } },
                ["services"] = new JsonObject { ["one-time-db-migrate"] = new JsonObject { ["image"] = "incoming" } } };
            File.WriteAllText(Path.Combine(state, "runtime.json"), ledger.ToJsonString());
            try
            {
                new Runtime(profile, session, commands, stack, state, (_, _) => throw new Exception("Unexpected helper")).ApplyDatabase();
                throw new Exception("A different migration ran without review.");
            }
            catch (MigrationReviewRequired guard)
            {
                if (guard.Conflict.Saved != old || guard.Conflict.Volume != volume || guard.Conflict.Incoming?.Length != 64)
                    throw new Exception("Incomplete migration diagnostics.");
                UpgradeCoordinator.CheckIdentity(guard.Conflict, ledger);
                var replaced = ledger.DeepClone().AsObject();
                replaced["id"] = Guid.NewGuid().ToString();
                try { UpgradeCoordinator.CheckIdentity(guard.Conflict, replaced); throw new Exception("Replaced identity accepted."); }
                catch (InvalidDataException) { }
                // A review cannot authorize a different migration that arrived
                // between taking the snapshot and entering maintenance mode.
                var different = guard.Conflict with { Incoming = old };
                try
                {
                    new Runtime(profile, session, commands, stack, state, (_, _) => throw new Exception("Unexpected helper"),
                        maintenancePort: 8443, recovery: different).ApplyDatabase();
                    throw new Exception("Accepted a stale migration review.");
                }
                catch (InvalidDataException error) when (error.Message.Contains("changed after review")) { }
                if (sql("SELECT value FROM marker") != "original") throw new Exception("A rejected migration changed the database.");
            }
            commands.Wsl("stop", "database");
            priorRuntime.StopAndQuiesce();
            var stoppedWorker = commands.Inspect("container", worker);
            if ((bool?)stoppedWorker?["State"]?["Running"] != false)
                throw new Exception($"Worker quiesce failed: {stoppedWorker?["State"]?["Status"] ?? "missing"}.");
            var predicted = new Installation(profile, profilePath, "", "").RecoveryBytes(commands, archiveImage);
            if (predicted <= 0)
                throw new Exception("The volume backup estimate missed the seeded database.");
            Console.WriteLine($"Cached volume backup estimate before buffer: {predicted} bytes.");
            UpgradeSpaceAcceptance.Measure(copy, "Cached volume backup", () =>
                Installation.TransferVolumes(commands, name, archiveImage, copy, restore: false, ledger));
            if (Directory.EnumerateFiles(copy, "*.vhdx", SearchOption.AllDirectories).Any())
                throw new Exception("Recovery copied the deployment disk.");
            commands.Wsl("system", "session", "terminate");
        }
        File.WriteAllText(profilePath, "original profile");
        File.WriteAllText(statusPath, "incomplete");
        RecoveryFiles.CopyTree(state, Path.Combine(copy, "state"));
        File.Copy(profilePath, Path.Combine(copy, "profile"));
        File.Copy(statusPath, Path.Combine(copy, "profile.status"));
        using (var candidate = new Session(settings))
        {
            candidate.Start();
            var retained = commands.Inspect("container", worker);
            if ((bool?)retained?["State"]?["Running"] != false)
                throw new Exception($"Backup session worker: {retained?["State"]?["Status"] ?? "missing"}; policy: {retained?["HostConfig"]?["RestartPolicy"]}.");
            var nextRuntime = new Runtime(profile, candidate, commands, servicePlan, state, (_, _) => "");
            nextRuntime.PublishIngress();
            if ((string?)commands.Inspect("container", worker)?["Id"] != workerId)
                throw new Exception("Publishing unchanged settings replaced the worker.");
            string ingressId = (string)commands.Inspect("container", name + "-traefik")!["Id"]!;
            servicePlan["services"]!["indexing-worker"]!["environment"]!["REVISION"] = "next";
            nextRuntime.PublishIngress();
            if ((string?)commands.Inspect("container", worker)?["Id"] == workerId ||
                (string?)commands.Inspect("container", name + "-traefik")?["Id"] != ingressId)
                throw new Exception("Publishing changed worker settings replaced the wrong services.");
            nextRuntime.StopAndQuiesce();
            commands.Wsl("start", "database");
            WaitForSql();
            sql("ALTER TABLE marker RENAME COLUMN value TO migrated; UPDATE marker SET migrated = 'failed candidate'");
            settingsFile("echo candidate > /settings/identity");
            File.WriteAllText(profilePath, "changed");
            File.WriteAllText(Path.Combine(state, "runtime.json"), "{}");
            commands.Wsl("stop", "database");
            Installation.TransferVolumes(commands, name, archiveImage, copy, restore: true);
            // Leave a partially recovered volume and reopen the session to replay recovery.
            settingsFile("rm /settings/identity");
            commands.Wsl("system", "session", "terminate");
        }
        UpgradeCoordinator.RestoreConfiguration(Path.Combine(copy, "state"), Path.Combine(copy, "profile"), state, profilePath, statusPath);
        using var restored = new Session(settings);
        restored.Start();
        Installation.TransferVolumes(commands, name, archiveImage, copy, restore: true);
        if (settingsFile("cat /settings/identity") != "original") throw new Exception("Service identity was lost.");
        commands.Wsl("start", "database");
        WaitForSql();
        if (sql("SELECT value FROM marker") != "original" || File.ReadAllText(profilePath) != "original profile" ||
            File.ReadAllText(statusPath) != "incomplete" || (string?)JsonNode.Parse(File.ReadAllText(Path.Combine(state, "runtime.json")))!["migration"] != old)
            throw new Exception("Recovery lost the original database, profile or migration identity.");
        if (release != null) DoclingAcceptance.Run(commands, profile, Path.GetFullPath(release));
        commands.Wsl("stop", "database");
        commands.Wsl("system", "session", "terminate");
        Console.WriteLine("Verified selective service replacement, PostgreSQL schema rollback, service-volume recovery, and replay after reopening WSLC.");
    }
}
