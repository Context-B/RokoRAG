using System.IO;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// Inspect the same release and rendered services that install will use. Keep the
// catalog in memory so editing the drive or GPU does not rerun the planner.
internal sealed class InstallationSpace(long staging, long archive, Dictionary<string, JsonObject> services)
{
    internal long DataBytes(string doclingGpu, string fastEmbedGpu, bool installAudio)
    {
        var sizes = new Dictionary<string, long>();
        foreach (var (name, variants) in services)
        {
            if (name == "docling-audio" && !installAudio) continue;
            var variant = variants["default"] ?? variants[(name == "fastembed" ? fastEmbedGpu : doclingGpu).Length == 0 ? "cpu" : "gpu"];
            if (variant == null) throw new InvalidDataException($"The release is missing an image variant for {name}.");
            sizes[(string)variant["reference"]!] = (long?)variant["sizeBytes"] ?? 0;
        }
        // The filtered import and expanded images coexist on the data drive.
        // Reserve the existing 10 GiB allowance for models and initial index growth.
        return checked(sizes.Values.Sum() + archive + (10L << 30));
    }

    internal static InstallationSpace Estimate(SetupInstallation.Resources resources)
    {
        var release = SetupRelease.Incoming;
        string source = SetupInstallation.Source;
        const long archiveBytes = 0;
        long stageBytes = StagingRequirement(release, archiveBytes);
        var existing = File.Exists(SetupInstallation.ProfilePath) ? DeploymentProfile.Read(SetupInstallation.ProfilePath) : null;
        return new(stageBytes, archiveBytes, SelectedServices(source, existing, resources));
    }

    internal static long StagingRequirement(SetupRelease release, long archiveBytes) =>
        Directory.Exists(release.DirectoryPath) ? 0 :
            RecoveryFiles.Files(new DirectoryInfo(AppContext.BaseDirectory)).Sum(f => f.Length);

    // Burn runs before the WPF runtime is available. Package a baseline
    // computed from the actual fresh-install CPU plan so its first disk check
    // uses the same image selection as the wizard.
    internal static long CleanInstallDataBytes(long archiveBytes)
    {
        var resources = new SetupInstallation.Resources(DeploymentProfile.MinimumMonitoringMemory, 2, "", "", 4, 1, 1);
        return new InstallationSpace(0, archiveBytes, SelectedServices(SetupInstallation.Source, null, resources)).DataBytes("", "", resources.InstallAudio);
    }

    static Dictionary<string, JsonObject> SelectedServices(string source, DeploymentProfile? existing, SetupInstallation.Resources resources)
    {
        string preview = Path.Combine(Path.GetTempPath(), $"rokorag-space-{Guid.NewGuid():N}.json");
        try
        {
            if (existing != null)
            {
                resources.Apply(existing.Document, diskEstimate: true);
                DeploymentProfile.EnableUpdateServices(existing.Document);
                Installation.Write(preview, existing.Document.ToJsonString());
            }
            else
            {
                var template = JsonNode.Parse(File.ReadAllText(Path.Combine(source, "deployment", "swarm", "development.json")))!.AsObject();
                resources.ApplySettings(template["settings"]!.AsObject());
                DeploymentProfile.Create(preview, template, source, SetupInstallation.Name, "localhost", 9443,
                    SetupInstallation.DefaultStorage, resources.Memory, resources.Cpus, diskEstimate: true);
            }
            var plan = new Installation(DeploymentProfile.Read(preview), preview, source, source).Plan();
            var references = plan["services"]!.AsObject().Select(s => ((string)s.Value!["image"]!).Split('@').Last()).ToHashSet();
            var images = JsonNode.Parse(File.ReadAllText(Path.Combine(source, "release-manifest.json")))!["images"]!.AsObject();
            return images.Where(s => s.Key == "docling-audio" || s.Value!.AsObject().Any(v => references.Contains(((string)v.Value!["reference"]!).Split('@').Last())))
                .ToDictionary(s => s.Key, s => s.Value!.AsObject());
        }
        finally { File.Delete(preview); }
    }

    internal void CheckStaging() => WindowsDisk.Require(SetupInstallation.Root, staging);

    internal string? StorageError(string path, string doclingGpu, string fastEmbedGpu, bool installAudio)
    {
        if (!Path.IsPathFullyQualified(path) || path.StartsWith(@"\\"))
            return "Choose an absolute storage folder on a local drive.";
        try
        {
            CheckStaging();
            // A recoverable database already has a WSLC disk and image cache.
            // RunIncomplete checks the selected images and backup volumes together.
            if (UpgradeCoordinator.CanReview(SetupInstallation.CurrentStatus()))
            {
                WindowsDisk.Require(path, 0);
                return null;
            }
            long needed = WindowsDisk.RequiredData(SetupInstallation.Root, path, staging, DataBytes(doclingGpu, fastEmbedGpu, installAudio));
            WindowsDisk.Require(path, needed);
            return null;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException)
        { return error.Message; }
    }
}
