using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// A real database row detects a rollback that restores only the ledger, or
// restores the VHDX without preserving the profile and incomplete status.
internal static class IncompleteRecoveryAcceptance
{
    internal static void Run(string name, string directory, string? release)
    {
        string disk = Path.Combine(directory, "disk"), state = Path.Combine(directory, "state");
        Directory.CreateDirectory(disk);
        Directory.CreateDirectory(state);
        string profilePath = Path.Combine(directory, "profile"), statusPath = Path.Combine(directory, "status");
        string copy = Path.Combine(directory, "snapshot"), volume = name + "-database";
        Directory.CreateDirectory(copy);
        var settings = new SessionSettings(name, disk) { CpuCount = 2, MemorySizeInMB = 4096 };
        var commands = new Commands(name);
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
            commands.Wsl("run", "-d", "--name", "database", "--network", "none", "-v", $"{volume}:/var/lib/postgresql/data",
                "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16-alpine");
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
            commands.Wsl("system", "session", "terminate");
        }
        File.WriteAllText(profilePath, "original profile");
        File.WriteAllText(statusPath, "incomplete");
        RecoveryFiles.CopyTree(state, Path.Combine(copy, "state"));
        RecoveryFiles.CopyTree(disk, Path.Combine(copy, "disk"));
        File.Copy(profilePath, Path.Combine(copy, "profile"));
        File.Copy(statusPath, Path.Combine(copy, "profile.status"));
        using (var candidate = new Session(settings))
        {
            candidate.Start();
            commands.Wsl("start", "database");
            WaitForSql();
            sql("UPDATE marker SET value = 'failed candidate'");
            File.WriteAllText(profilePath, "changed");
            File.WriteAllText(Path.Combine(state, "runtime.json"), "{}");
            commands.Wsl("stop", "database");
            commands.Wsl("system", "session", "terminate");
        }
        UpgradeCoordinator.RestoreIncompleteSnapshot(Path.Combine(copy, "state"), Path.Combine(copy, "disk"),
            Path.Combine(copy, "profile"), state, disk, profilePath, statusPath);
        using var restored = new Session(settings);
        restored.Start();
        commands.Wsl("start", "database");
        WaitForSql();
        if (sql("SELECT value FROM marker") != "original" || File.ReadAllText(profilePath) != "original profile" ||
            File.ReadAllText(statusPath) != "incomplete" || (string?)JsonNode.Parse(File.ReadAllText(Path.Combine(state, "runtime.json")))!["migration"] != old)
            throw new Exception("Recovery lost the original database, profile or migration identity.");
        if (release != null) DoclingAcceptance.Run(commands, profile, Path.GetFullPath(release));
        commands.Wsl("stop", "database");
        commands.Wsl("system", "session", "terminate");
        Console.WriteLine("Verified the migration guard and restored the original PostgreSQL row, ledger, profile and incomplete status.");
    }
}
