using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// Keep the previous profile until a restarted deployment passes readiness.
// Certificate revisions are immutable and live separately from this journal.
internal static class AdvancedConfiguration
{
    static string RollbackPath => Path.Combine(SetupInstallation.Root, "settings-rollback.json");
    internal static bool Pending => File.Exists(RollbackPath);

    internal static JsonObject ValidateCertificate(string hostname, CertificateInput input, string payload)
        => JsonNode.Parse(Commands.Run(PackageLayout.Python(payload),
            ["-m", "scripts.deployment.windows_plan", "validate-certificate"], payload,
            CertificateRequest(hostname, "", input)))!.AsObject();

    internal static string StageCertificate(CertificateInput? input, string payload)
    {
        var revision = Guid.NewGuid().ToString("N");
        var installation = SetupInstallation.Open(payload);
        if (input is null) installation.GenerateCertificate(revision);
        else installation.ImportCertificate(CertificateRequest(SetupInstallation.ConsoleUri().Host, revision, input));
        return revision;
    }

    static string CertificateRequest(string hostname, string revision, CertificateInput input)
        => JsonSerializer.Serialize(new
        {
            hostname, revision, certificate = input.Certificate, key = input.Key,
            trust = input.Trust, password = input.Password, pfx = input.Pfx
        });

    static void SelectCertificate(JsonObject document, string revision, bool generated)
    {
        var ingress = document["ingress"]!.AsObject();
        ingress["mode"] = generated ? "generated" : "manual";
        ingress["revision"] = revision;
    }

    internal static string? CertificateTrustPath(string revision)
    {
        var path = Path.Combine(SetupInstallation.Open().State, "ingress", "certificates", revision, "ca.pem");
        return File.Exists(path) ? path : null;
    }

    internal static void SaveDraftCertificate(string revision, bool generated = false)
    {
        var document = DeploymentProfile.Read(SetupInstallation.ProfilePath).Document;
        SelectCertificate(document, revision, generated);
        Installation.Write(SetupInstallation.ProfilePath, document.ToJsonString());
    }

    internal static void Apply(string revision, bool generated, SetupRelease release)
    {
        // Control holds update.lock through staging, trust approval and apply.
        var candidate = DeploymentProfile.Read(SetupInstallation.ProfilePath).Document;
        SelectCertificate(candidate, revision, generated);
        ApplyProfile(candidate, release);
    }

    internal static void ApplyResources(SetupInstallation.Resources resources, SetupRelease release, IProgress<string> progress)
    {
        using var operation = MaintenanceStop.UpdateLock();
        if (SetupRelease.Active != release || UpgradeCoordinator.Pending != null || Pending ||
            (MaintenanceStop.Pending && !MaintenanceStop.Matches(release.Id)))
            throw new InvalidOperationException("The installation changed. Reopen Setup to review its current settings.");
        var candidate = DeploymentProfile.Read(SetupInstallation.ProfilePath).Document;
        resources.Apply(candidate);
        ApplyProfile(candidate, release, progress);
    }

    static void ApplyProfile(JsonObject candidate, SetupRelease release, IProgress<string>? progress = null)
    {
        using (var startup = new FileStream(Path.Combine(SetupInstallation.Root, "start.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
        {
            Installation.Write(RollbackPath, File.ReadAllText(SetupInstallation.ProfilePath));
            // The settings transaction now owns the restart after bundle maintenance.
            if (MaintenanceStop.Matches(release.Id)) MaintenanceStop.Clear();
        }
        try
        {
            progress?.Report("Stopping the current RokoRAG session…");
            UpgradeCoordinator.StopRuntime();
            progress?.Report("Saving settings and starting RokoRAG…");
            Installation.Write(SetupInstallation.ProfilePath, candidate.ToJsonString());
            RestartWith(release, progress);
            File.Delete(RollbackPath);
        }
        catch (Exception failure)
        {
            try { RecoverCore(release, progress); }
            catch (Exception recovery)
            {
                throw new InvalidOperationException($"Could not apply settings: {failure.Message}\n\nPrevious settings need recovery: {recovery.Message}", recovery);
            }
            throw new InvalidOperationException($"The previous settings were restored. {failure.Message}", failure);
        }
    }

    internal static void Recover(SetupRelease release)
    {
        using var operation = MaintenanceStop.UpdateLock();
        if (UpgradeCoordinator.Pending != null ||
            (MaintenanceStop.Pending && !MaintenanceStop.Matches(release.Id)))
            throw new InvalidOperationException("Finish the setup operation before recovering settings.");
        // A power loss can leave both markers during the settings handoff.
        if (MaintenanceStop.Pending)
        {
            using var startup = MaintenanceStop.StartLock();
            MaintenanceStop.Clear();
        }
        RecoverCore(release);
    }

    static void RecoverCore(SetupRelease release, IProgress<string>? progress = null)
    {
        progress?.Report("Stopping RokoRAG to restore the previous settings…");
        UpgradeCoordinator.StopRuntime();
        Installation.Write(SetupInstallation.ProfilePath, File.ReadAllText(RollbackPath));
        progress?.Report("Restarting with the previous settings…");
        RestartWith(release, progress == null ? null : new RecoveryProgress(progress));
        File.Delete(RollbackPath);
    }

    sealed class RecoveryProgress(IProgress<string> progress) : IProgress<string>
    {
        public void Report(string detail) => progress.Report($"Restoring previous settings: {detail}");
    }

    static void RestartWith(SetupRelease release, IProgress<string>? progress)
    {
        SetupInstallation.Start(new(), release);
        UpgradeCoordinator.WaitFor("ready", progress);
    }
}
