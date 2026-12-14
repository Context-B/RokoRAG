using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// The MSI stages incoming files in Programs. Running hosts and rollback use
// protected copies outside the MSI directory, so a later MSI can be installed
// while the active release continues serving requests.
internal sealed record SetupRelease(string Id, string Version, string Artifact)
{
    static string ActivePath => Path.Combine(SetupInstallation.Root, "active-release.json");
    static string Releases => Path.Combine(SetupInstallation.Root, "releases");
    internal string DirectoryPath => Path.Combine(Releases, Id);
    internal string Payload => Path.Combine(DirectoryPath, "payload");
    internal string Executable => Path.Combine(DirectoryPath, "RokoRAG.Setup.exe");

    internal static SetupRelease Incoming => ReadFiles(AppContext.BaseDirectory);
    internal static SetupRelease? Active => File.Exists(ActivePath)
        ? JsonSerializer.Deserialize<SetupRelease>(File.ReadAllText(ActivePath)) ?? throw new InvalidDataException("The active release record is invalid.")
        : null;

    static SetupRelease ReadFiles(string directory)
    {
        var metadata = SetupInstallation.Requirements(directory);
        if (!System.Version.TryParse(metadata.InstallerVersion, out _))
            throw new InvalidDataException("This setup package does not identify its release.");
        var manifest = Path.Combine(directory, "payload", "release-manifest.json");
        using var stream = File.OpenRead(manifest);
        var hash = Convert.ToHexString(SHA256.HashData(stream));
        var artifact = (string?)JsonNode.Parse(File.ReadAllText(manifest))?["version"]
            ?? throw new InvalidDataException("The application release identity is missing.");
        return new(hash + "-" + metadata.InstallerVersion, metadata.InstallerVersion!, artifact);
    }

    internal bool MatchesManifest() => ReadFiles(DirectoryPath) == this;

    internal SetupRelease Stage()
    {
        Installation.EnsurePrivateState(SetupInstallation.Root);
        Installation.EnsurePrivateState(Releases);
        if (Directory.Exists(DirectoryPath))
        {
            Verify();
            return this;
        }

        // An interrupted copy has no published release path and cannot be started.
        var staging = Path.Combine(Releases, "incoming-" + Guid.NewGuid().ToString("N"));
        try
        {
            var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "payload", "release-manifest.json")))!;
            var covered = manifest["files"]!.AsObject().Select(file =>
                Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "payload", file.Key))).ToHashSet(StringComparer.OrdinalIgnoreCase);
            RecoveryFiles.CopyTree(AppContext.BaseDirectory, staging, verifiedByManifest: covered);
            VerifyAt(staging);
            Directory.Move(staging, DirectoryPath);
        }
        finally { if (Directory.Exists(staging)) Directory.Delete(staging, recursive: true); }
        return this;
    }

    internal void Verify() => VerifyAt(DirectoryPath);

    void VerifyAt(string directory)
    {
        if (Id.Length > 90 || Id.Any(c => !char.IsAsciiHexDigit(c) && c != '-' && c != '.')
            || ReadFiles(directory) != this || !File.Exists(Path.Combine(directory, "RokoRAG.Setup.exe")))
            throw new InvalidDataException("The locally staged version is incomplete or has changed.");
        string payload = Path.Combine(directory, "payload");
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(payload, "release-manifest.json")))!.AsObject();
        Installation.VerifyReleaseFiles(payload, manifest);
    }

    internal void Activate()
    {
        Verify();
        Installation.Write(ActivePath, JsonSerializer.Serialize(this));
    }
}

internal static class RecoveryFiles
{
    internal static IEnumerable<FileInfo> Files(DirectoryInfo directory)
    {
        AssertLocal(directory);
        foreach (var entry in directory.EnumerateFileSystemInfos())
        {
            AssertLocal(entry);
            if (entry is DirectoryInfo child)
            {
                foreach (var file in Files(child)) yield return file;
            }
            else if (entry is FileInfo file) yield return file;
        }
    }

    static void AssertLocal(FileSystemInfo entry)
    {
        if ((entry.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new IOException("Setup recovery does not support linked files or folders.");
    }

    // The root ACL protects the ciphertext, TLS keys, and deployment credentials.
    internal static void CopyTree(string from, string to, Action<string, string>? verified = null,
        IReadOnlySet<string>? verifiedByManifest = null)
    {
        var source = new DirectoryInfo(from);
        AssertLocal(source);
        Installation.EnsurePrivateState(to);
        foreach (var entry in source.EnumerateFileSystemInfos())
        {
            AssertLocal(entry);
            var target = Path.Combine(to, entry.Name);
            if (entry is DirectoryInfo) CopyTree(entry.FullName, target, verified, verifiedByManifest);
            else
            {
                File.Copy(entry.FullName, target);
                if (verifiedByManifest?.Contains(entry.FullName) == true) continue;
                using var original = File.OpenRead(entry.FullName);
                using var copy = File.OpenRead(target);
                var hash = SHA256.HashData(copy);
                if (!SHA256.HashData(original).AsSpan().SequenceEqual(hash))
                    throw new IOException($"Recovery copy failed verification for {entry.Name}.");
                verified?.Invoke(target, Convert.ToHexString(hash));
            }
        }
    }

    internal static void RestoreTree(string snapshot, string live)
    {
        string source = Path.TrimEndingDirectorySeparator(Path.GetFullPath(snapshot));
        string target = Path.TrimEndingDirectorySeparator(Path.GetFullPath(live));
        if (target == Path.GetPathRoot(target) || source == Path.GetPathRoot(source) ||
            (source + "\\").StartsWith(target + "\\", StringComparison.OrdinalIgnoreCase) ||
            (target + "\\").StartsWith(source + "\\", StringComparison.OrdinalIgnoreCase))
            throw new IOException("Recovery requires separate snapshot and deployment folders.");
        foreach (var path in new[] { source, target })
            for (var parent = new DirectoryInfo(path).Parent; parent != null; parent = parent.Parent)
                AssertLocal(parent);
        _ = Files(new DirectoryInfo(source)).Count();
        if (Directory.Exists(live))
        {
            _ = Files(new DirectoryInfo(target)).Count();
            Directory.Delete(target, recursive: true);
        }
        // The journal stays in restoring until both trees have been copied.
        // A retry can discard any partial copy and read the same snapshot.
        CopyTree(source, target);
    }
}
