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
            RecoveryFiles.CopyTree(AppContext.BaseDirectory, staging);
            var payload = Path.Combine(staging, "payload");
            if (ArchiveFile(payload) is FileInfo media)
            {
                var target = Path.Combine(payload, "images", "local-images.tar");
                if (!File.Exists(target))
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(target)!);
                    media.CopyTo(target);
                }
            }
            VerifyAt(staging);
            Directory.Move(staging, DirectoryPath);
        }
        finally { if (Directory.Exists(staging)) Directory.Delete(staging, recursive: true); }
        return this;
    }

    internal FileInfo? ArchiveFile(string payload)
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(payload, "release-manifest.json")))!;
        if (manifest["imageArchive"] == null) return null;
        if ((string?)manifest["imageArchive"]!["path"] != "images/local-images.tar")
            throw new InvalidDataException("Invalid Windows image archive path.");
        var local = new FileInfo(Path.Combine(payload, "images", "local-images.tar"));
        if (local.Exists) return local;
        var staged = new FileInfo(Path.Combine(Payload, "images", "local-images.tar"));
        if (staged.Exists) return staged;
        var name = $"RokoRAG-images-{Version}.tar";
        var folder = Microsoft.Win32.Registry.GetValue(@"HKEY_CURRENT_USER\Software\Context B\RokoRAG\ImageMedia", Version, null) as string;
        if (folder != null && File.Exists(Path.Combine(folder, name))) return new FileInfo(Path.Combine(folder, name));
        throw new FileNotFoundException($"Place {name} beside RokoRAG-Setup.exe and reopen the installer.");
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
    internal static void CopyTree(string from, string to, Action<string, string>? verified = null)
    {
        var source = new DirectoryInfo(from);
        AssertLocal(source);
        Installation.EnsurePrivateState(to);
        foreach (var entry in source.EnumerateFileSystemInfos())
        {
            AssertLocal(entry);
            var target = Path.Combine(to, entry.Name);
            if (entry is DirectoryInfo) CopyTree(entry.FullName, target, verified);
            else
            {
                File.Copy(entry.FullName, target);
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
