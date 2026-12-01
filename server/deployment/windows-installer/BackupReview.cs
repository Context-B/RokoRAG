using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Microsoft.WSL.Containers;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// Review uses a private staging volume and can open a temporary WSL session
// before enrollment. A running installation can keep serving requests.
internal static class BackupReview
{
    static string ReplacementPath => Path.Combine(SetupInstallation.Root, "replacement-backup.json");

    internal static void RememberReplacement(JsonObject review)
    {
        if (SetupRelease.Active != null || File.Exists(SetupInstallation.ProfilePath) || File.Exists(SetupInstallation.CompletedPath))
            throw new InvalidOperationException("Replacement-PC recovery must begin before creating the installation.");
        if ((bool?)review["replacement_ready"] != true)
            throw new InvalidDataException("This backup requires its original installation credentials. Restore it on the original installation.");
        Installation.Write(ReplacementPath, review.ToJsonString());
    }

    internal static JsonObject? PendingReplacement => File.Exists(ReplacementPath) ? JsonNode.Parse(File.ReadAllText(ReplacementPath))!.AsObject() : null;

    internal static bool IsReplacement(JsonObject review) => File.Exists(ReplacementPath)
        && JsonNode.DeepEquals(review, JsonNode.Parse(File.ReadAllText(ReplacementPath)));

    internal static void ClearReplacement() { if (File.Exists(ReplacementPath)) File.Delete(ReplacementPath); }
    internal static JsonObject Verify(string package, string identityFile, string storage, IProgress<string> progress)
    {
        string identity = ReadIdentity(identityFile);
        var release = SetupRelease.Incoming.Stage();
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release.Payload, "release-manifest.json")))!.AsObject();
        string Image(string service) => (string)manifest["images"]![service]!["default"]!["reference"]!;
        string console = Image("console"), postgres = Image("postgres");
        string? installation = null;
        if (File.Exists(SetupInstallation.ProfilePath))
        {
            string ledger = Path.Combine(SetupInstallation.Open().State, "runtime.json");
            if (File.Exists(ledger))
                installation = Guid.Parse((string)JsonNode.Parse(File.ReadAllText(ledger))!["id"]!).ToString();
        }
        JsonObject CheckRelease(Commands engine)
        {
            var result = Inspect(engine, package, identity, postgres, console, installation, progress);
            if ((string?)result["release_sha256"] is { } digest &&
                !release.Id.StartsWith(digest + "-", StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Use the Windows release that produced this export.");
            if (installation != null) SetupInstallation.Open(release.Payload).CheckRecoveryKey(result);
            return result;
        }
        // Share the running engine so a minimum-size PC need not run two guests.
        if (SetupRelease.Active == release && SetupInstallation.IsRunning())
        {
            var commands = new Commands(SetupInstallation.Name);
            Installation.CheckExportIdle(commands, SetupInstallation.Name, console);
            return CheckRelease(commands);
        }
        Directory.CreateDirectory(storage);
        long images = new[] { "console", "postgres" }.Sum(service => (long)manifest["images"]![service]!["default"]!["sizeBytes"]!);
        WindowsDisk.Require(storage, checked(3 * new FileInfo(package).Length + 2 * images));
        var name = "restore-" + Guid.NewGuid().ToString("N");
        string directory = Path.Combine(Path.GetFullPath(storage), name);
        Installation.EnsurePrivateState(directory);
        try
        {
            // Recovery fits the same two-core, 4 GiB guest as a minimum install.
            using var session = new Session(new SessionSettings(name, directory)
                { CpuCount = 2, MemorySizeInMB = 4096, HostLoopback = "host.wslc.internal" });
            session.Start();
            var commands = new Commands(name);
            try
            {
                progress.Report("Preparing the recovery images…");
                string[] references = [console, postgres];
                if (manifest["developmentRegistry"] is JsonObject registry)
                    Installation.TrustDevelopmentRegistry(commands, release.Payload, manifest, registry, references);
                var archive = manifest["imageArchive"];
                var bundled = archive?["references"]?.AsArray().Select(item => (string)item!).Intersect(references).ToArray() ?? [];
                if (bundled.Length > 0)
                {
                    var selected = Path.Combine(directory, "recovery-images.tar");
                    Commands.Run(PackageLayout.Python(release.Payload), ["-m", "scripts.deployment.windows_images"],
                        release.Payload, JsonSerializer.Serialize(new {source = Path.Combine(release.Payload, "images", "local-images.tar"),
                            destination = selected, references = bundled}));
                    commands.Wsl("image", "load", "--quiet", "--input", selected);
                    File.Delete(selected);
                }
                foreach (string image in references.Except(bundled))
                {
                    if (!Regex.IsMatch(image, "@sha256:[0-9a-f]{64}\\z"))
                        throw new InvalidDataException("The recovery release requires digest-pinned registry images.");
                    commands.Wsl("image", "pull", "--quiet", image);
                }
                return CheckRelease(commands);
            }
            finally { commands.Wsl("system", "session", "terminate"); }
        }
        finally { Directory.Delete(directory, recursive: true); }
    }
    internal static JsonObject Inspect(Commands commands, string package, string identity, string postgres, string console,
        string? installation, IProgress<string> progress)
    {
        string stage = "backup-review-" + Guid.NewGuid().ToString("N");
        commands.Wsl("volume", "create", stage);
        try
        {
            progress.Report("Checking backup checksums, encryption keys and database version…");
            var review = JsonNode.Parse(commands.WslWithInput(JsonSerializer.Serialize(new { identity, image = postgres, console, installation }),
                "run", "--rm", "-i", "--network", "none", "-v", package + ":/input/package:ro",
                "-v", stage + ":/recovery", "--entrypoint", "/app/.venv/bin/python", console,
                "-m", "console.windows_restore_worker"))!.AsObject();
            progress.Report("Verifying the PostgreSQL physical backup…");
            commands.Wsl("run", "--rm", "--network", "none", "--user", "0",
                "-v", stage + ":/recovery:ro", "--entrypoint", "pg_verifybackup", postgres,
                "-s", "-n", "--ignore=pg_tde/wal_keys", "/recovery/database");
            if (installation != null && installation != (string?)review["installation_id"])
                throw new InvalidDataException("This backup belongs to another installation.");
            return review;
        }
        finally { commands.Wsl("volume", "rm", stage); }
    }

    internal static string ReadIdentity(string identityFile)
    {
        if (new FileInfo(identityFile).Length > 65536)
            throw new InvalidDataException("Select an age identity file containing one private key.");
        string[] keys = File.ReadAllLines(identityFile).Select(line => line.Trim())
            .Where(line => line.Length != 0 && !line.StartsWith('#')).ToArray();
        if (keys.Length != 1 || !keys[0].StartsWith("AGE-SECRET-KEY-1", StringComparison.Ordinal))
            throw new InvalidDataException("Select an age identity file containing one private key.");
        return keys[0];
    }
}
