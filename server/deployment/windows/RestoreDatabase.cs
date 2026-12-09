using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;

namespace RokoRAG.Deploy;

internal sealed partial class Installation
{
    internal void CheckRecoveryKey(JsonObject review, string? candidate = null)
    {
        var key = Helper("key", JsonSerializer.Serialize(new { installation_id = (string)review["installation_id"]!, candidate }));
        if (key == "missing" || !CryptographicOperations.FixedTimeEquals(SHA256.HashData(Convert.FromBase64String(key)),
            Convert.FromHexString((string)review["key_sha256"]!)))
            throw new InvalidDataException("The Native database encryption key differs from the backup.");
    }

    internal static void CheckExportIdle(Commands commands, string owner, string console)
    {
        if (!ExportIdle(commands, owner, console))
            throw new InvalidOperationException("Finish or cancel the active backup or delivery before maintenance.");
    }

    internal static bool ExportIdle(Commands commands, string owner, string console)
    {
        var volume = owner + "-backup-jobs";
        var info = commands.Inspect("volume", volume);
        if (info == null) return true;
        if ((string?)info["Labels"]?["rokorag.installation"] != owner)
            throw new InvalidDataException("The saved backup job history belongs to a different installation.");
        const string probe = """
            import os, sqlite3
            busy = False
            if os.path.isfile('/jobs/manager.sqlite3'):
                with sqlite3.connect('file:/jobs/manager.sqlite3?mode=ro', uri=True) as db:
                    busy = db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone() is not None
            print('busy' if busy else 'idle')
            """;
        return commands.Wsl("run", "--rm", "--network", "none", "-v", volume + ":/jobs:ro",
            "--entrypoint", "/app/.venv/bin/python", console, "-c", probe) switch
        {
            "idle" => true,
            "busy" => false,
            _ => throw new InvalidDataException("Could not verify backup and delivery activity.")
        };
    }
    internal void PrepareCleanRestore(InstallInputs inputs)
    {
        if (File.Exists(Path.Combine(State, "runtime.json")))
            throw new InvalidDataException("A database already exists. Use the installed recovery workflow.");
        string storage = Path.Combine(profile.Storage, profile.Name);
        string saved = Path.Combine(State, "storage.txt");
        if (File.Exists(saved) && !string.Equals(File.ReadAllText(saved), storage, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The saved WSL storage changed.");
        if (!File.Exists(saved) && Directory.Exists(storage) && Directory.EnumerateFileSystemEntries(storage).Any())
            throw new InvalidDataException("Select empty WSL storage for replacement-PC recovery.");
        Helper("enroll", JsonSerializer.Serialize(new { pairing_code = inputs.PairingCode }));
        inputs.ClearPairing();
        Helper("prepare");
        Directory.CreateDirectory(storage);
        Write(saved, storage);
    }
    // The Setup coordinator owns the maintenance lease and a cold volume
    // snapshot. Recheck every identity inside that boundary before promotion.
    internal void RecoverDatabase(string package, string identity, JsonObject reviewed, bool replacement)
    {
        var ledgerPath = Path.Combine(State, "runtime.json");
        var ledger = replacement && !File.Exists(ledgerPath) ? new JsonObject() : JsonNode.Parse(File.ReadAllText(ledgerPath))!.AsObject();
        if (!replacement && (string?)ledger["id"] != (string?)reviewed["installation_id"])
            throw new InvalidDataException("The backup belongs to a different installation.");
        var settings = new SessionSettings(profile.Name, Path.Combine(profile.Storage, profile.Name))
            { MemorySizeInMB = profile.Memory, EnableGpu = profile.UsesGpu, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint count) settings.CpuCount = count;
        using var session = new Session(settings);
        session.Start();
        var commands = new Commands(profile.Name);
        try
        {
            var services = Plan()["services"]!;
            string pg = (string)services["postgres"]!["image"]!;
            string console = (string)services["console"]!["image"]!;
            CheckExportIdle(commands, profile.Name, console);
            string volume = profile.Name + "_postgres_data";
            var saved = commands.Inspect("volume", volume);
            if (replacement)
            {
                if (saved != null || ledger.Count != 0) throw new DatabaseIdentityFailure();
                commands.Wsl("volume", "create", "--label", $"rokorag.installation={profile.Name}", volume);
            }
            else if (saved == null || (string?)saved["Labels"]?["rokorag.installation"] != profile.Name ||
                (string?)ledger["database"] != volume || (string?)saved["CreatedAt"] != (string?)ledger["databaseCreated"])
                throw new DatabaseIdentityFailure();
            if (commands.Wsl("container", "list", "-q", "--filter", "volume=" + volume).Length != 0)
                throw new InvalidOperationException("PostgreSQL storage is still in use.");
            string candidate = "recovery-" + Guid.NewGuid().ToString("N");
            commands.Wsl("volume", "create", candidate);
            try
            {
                var verified = JsonNode.Parse(commands.WslWithInput(JsonSerializer.Serialize(new {
                    identity, image = pg, console, material = true, installation = (string?)reviewed["installation_id"] }),
                    "run", "--rm", "-i", "--network", "none", "-v", package + ":/input/package:ro",
                    "-v", candidate + ":/recovery", "--entrypoint", "/app/.venv/bin/python", console,
                    "-m", "console.windows_restore_worker"));
                if (!JsonNode.DeepEquals(verified?["review"], reviewed))
                    throw new InvalidDataException("The backup changed after review.");
                var sourceId = (string)reviewed["installation_id"]!;
                CheckRecoveryKey(reviewed, replacement ? (string?)verified!["key"] : null);
                if (verified!["material"] is JsonObject material)
                    Helper("restore-credentials", material.ToJsonString());
                else if (replacement)
                    throw new InvalidDataException("This backup requires the original installation credentials.");
                ledger["id"] = sourceId;
                var pgdata = (string)services["postgres"]!["environment"]!["PGDATA"]!;
                PublishRecoveredDatabase(commands, candidate, volume, pg, pgdata, (string)reviewed["postgres_version"]!, replacement);
                // The backup can predate migrations already recorded on this host.
                ledger.Remove("migration");
                Write(ledgerPath, ledger.ToJsonString());
            }
            finally { commands.Wsl("volume", "rm", candidate); }
        }
        finally { commands.Wsl("system", "session", "terminate"); }
    }
    internal static void PublishRecoveredDatabase(Commands commands, string candidate, string volume, string pg,
        string pgdata, string major, bool replacement)
    {
        if (pgdata != "/var/lib/postgresql/" + major + "/docker")
            throw new InvalidDataException("The release uses an incompatible PostgreSQL data layout.");
        commands.Wsl("run", "--rm", "--network", "none", "-u", "0", "-v", candidate + ":/recovery:ro",
            "-v", volume + ":/var/lib/postgresql", "--entrypoint", "/bin/bash", pg, "-ec",
            """
            test "$(readlink -m -- "$1")" = "$1"
            if test "$2" = new; then
                test ! -e "$1"
                mkdir -p "$(dirname "$1")"
            else
                test -f "$1/PG_VERSION"
            fi
            pg_verifybackup -s -n --ignore=pg_tde/wal_keys /recovery/database
            mkdir -m 0700 "$1.incoming"
            cp -a /recovery/database/. "$1.incoming/"
            chown -R postgres:postgres "$1.incoming"
            if test "$2" = installed; then mv -T "$1" "$1.previous"; fi
            mv -T "$1.incoming" "$1"
            if test "$2" = installed; then rm -rf -- "$1.previous"; fi
            """.ReplaceLineEndings("\n"), "restore", pgdata, replacement ? "new" : "installed");
    }
}
