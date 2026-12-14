using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;

namespace RokoRAG.Deploy;

// Cold physical backups retain PostgreSQL encryption and filesystem metadata.
// Restoring into the existing volumes preserves the identities in runtime.json.
internal sealed partial class Installation
{
    internal sealed record SavedVolume(string Name, string Created, string Archive);

    internal void WithRecoverySession(Action<Commands, string> action)
    {
        string image = (string)Plan()["services"]!["postgres"]!["image"]!;
        WithColdSession((_, commands) => action(commands, image));
    }

    // A stopped installation can still have durable running jobs. Inspect its
    // installed schema with only PostgreSQL and a private maintenance process.
    internal void WithStoppedIndexingApi(Action<string> review)
    {
        var prepared = JsonNode.Parse(Helper("prepare"))!.AsObject();
        WithColdSession((session, commands) =>
        {
            var runtime = new Runtime(profile, session, commands, prepared, State, Helper);
            runtime.WithIndexingReview(review);
        });
    }

    void WithColdSession(Action<Session, Commands> action)
    {
        var settings = new SessionSettings(profile.Name, Path.Combine(profile.Storage, profile.Name))
        { MemorySizeInMB = profile.Memory, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint count) settings.CpuCount = count;
        using var session = new Session(settings);
        session.Start();
        var commands = new Commands(profile.Name);
        try { action(session, commands); }
        finally { commands.Wsl("system", "session", "terminate"); }
    }

    static Dictionary<string, string> OwnedVolumes(Commands commands, string owner)
    {
        var result = new Dictionary<string, string>();
        string names = commands.Wsl("volume", "list", "-q", "--filter", $"label=rokorag.installation={owner}");
        var selected = names.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)
            .Where(name => name != owner + "-volatile-keys").ToHashSet(StringComparer.Ordinal);
        if (selected.Count == 0) return result;
        var inventory = JsonNode.Parse(commands.Wsl(["system", "session", "run", "docker", "volume", "inspect", .. selected]))!.AsArray();
        foreach (var info in inventory)
        {
            string name = (string)info!["Name"]!;
            if (!selected.Remove(name) || (string?)info["Labels"]?["rokorag.installation"] != owner)
                throw new InvalidDataException($"Volume {name} changed ownership during recovery.");
            result.Add(name, (string?)info["CreatedAt"] ?? throw new IOException($"Missing volume identity for {name}."));
        }
        if (selected.Count != 0) throw new IOException("Recovery volume inventory changed during inspection.");
        return result;
    }

    internal long RecoveryBytes() => RecoveryBytes(new Commands(profile.Name), (string)Plan()["services"]!["postgres"]!["image"]!);

    internal long RecoveryBytes(Commands commands, string image)
    {
        var volumes = OwnedVolumes(commands, profile.Name);
        if (volumes.Count == 0) return 0;
        // Mount every volume read-only in a single short-lived sizing container.
        var args = new List<string> { "system", "session", "run", "docker", "run", "--rm", "--pull=never", "--network", "none", "-u", "0" };
        int index = 0;
        foreach (string name in volumes.Keys)
            args.AddRange(["-v", $"{name}:/rokorag-recovery/v{index++}:ro"]);
        args.AddRange(["--entrypoint", "/bin/sh", image, "-ec",
            """for p in /rokorag-recovery/v*; do du -sb "$p"; du --inodes -s "$p"; done"""]);
        var sizes = commands.Wsl([.. args]).Split('\n', StringSplitOptions.RemoveEmptyEntries)
            .Select(line => long.Parse(line.Split('\t')[0])).ToArray();
        if (sizes.Length != volumes.Count * 2) throw new IOException("Incomplete recovery volume sizes.");
        long bytes = 0;
        // Allow tar headers and padding per inode, and an end record per archive.
        for (int i = 0; i < sizes.Length; i += 2)
            bytes = checked(bytes + sizes[i] + sizes[i + 1] * 1024 + 10240);
        return bytes;
    }

    internal static void TransferVolumes(Commands commands, string owner, string image, string directory, bool restore,
        JsonNode? ledger = null)
    {
        string index = Path.Combine(directory, "volumes.json");
        var volumes = OwnedVolumes(commands, owner);
        var entries = restore
            ? JsonSerializer.Deserialize<SavedVolume[]>(File.ReadAllText(index)) ?? throw new InvalidDataException("Missing volume inventory.")
            : volumes.Select((pair, i) => new SavedVolume(pair.Key, pair.Value, $"{i}.tar")).ToArray();
        if (ledger?["database"] is JsonNode database && !entries.Any(entry =>
            entry.Name == (string?)database && entry.Created == (string?)ledger["databaseCreated"]))
            throw new DatabaseIdentityFailure();
        foreach (var entry in entries)
            if (!volumes.TryGetValue(entry.Name, out string? created) || created != entry.Created ||
                Path.GetFileName(entry.Archive) != entry.Archive || !entry.Archive.EndsWith(".tar", StringComparison.Ordinal))
                throw new InvalidDataException($"Recovery volume identity changed: {entry.Name}.");
        // Check all writers before modifying any volume, including after a power loss.
        foreach (string name in volumes.Keys)
            if (commands.Wsl("container", "list", "-q", "--filter", "volume=" + name).Length != 0)
                throw new InvalidOperationException($"Stop containers using {name} before recovery.");
        foreach (var entry in entries)
        {
            string script = restore
                ? "find /rokorag-recovery-data -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar --numeric-owner --xattrs --acls -xpf \"$1\" -C /rokorag-recovery-data"
                : "tar --sparse --numeric-owner --xattrs --acls -cpf \"$1\" -C /rokorag-recovery-data . && tar --numeric-owner --xattrs --acls -df \"$1\" -C /rokorag-recovery-data";
            commands.Wsl("run", "--rm", "--network", "none", "-u", "0", "-v", entry.Name + (restore ? ":/rokorag-recovery-data" : ":/rokorag-recovery-data:ro"),
                "-v", directory + (restore ? ":/rokorag-recovery-archives:ro" : ":/rokorag-recovery-archives"), "--entrypoint", "/bin/sh", image,
                "-ec", script, "volume-recovery", "/rokorag-recovery-archives/" + entry.Archive);
        }
        if (!restore) Write(index, JsonSerializer.Serialize(entries));
        else foreach (string extra in volumes.Keys.Except(entries.Select(entry => entry.Name)))
        {
            // A stopped service introduced by the failed release can still hold
            // this volume. Release only stopped containers owned by this app.
            string attached = commands.Wsl("container", "list", "--all", "-q", "--filter", "volume=" + extra);
            foreach (string id in attached.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
            {
                var info = JsonNode.Parse(commands.Wsl("container", "inspect", id))![0]!;
                if ((string?)info["Config"]?["Labels"]?["rokorag.installation"] != owner ||
                    (bool?)info["State"]?["Running"] != false)
                    throw new InvalidDataException($"Cannot release recovery volume {extra} from {id}.");
                commands.Wsl("container", "remove", id);
            }
            commands.Wsl("volume", "rm", extra);
        }
    }
}
