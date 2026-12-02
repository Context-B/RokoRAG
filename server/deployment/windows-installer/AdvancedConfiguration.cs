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
        foreach (var field in new[] { "challenge", "email", "staging" }) ingress.Remove(field);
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

    internal static void ApplyResources(SetupInstallation.Resources resources, SetupRelease release, string reviewedProfile, IProgress<string> progress)
    {
        using var operation = MaintenanceStop.UpdateLock();
        if (SetupRelease.Active != release || UpgradeCoordinator.Pending != null || Pending || MaintenanceStop.Pending)
            throw new InvalidOperationException("The installation changed. Reopen Setup to review its current settings.");
        var profile = DeploymentProfile.Parse(reviewedProfile);
        if (resources == SetupInstallation.Resources.FromProfile(profile)) return;
        resources.Apply(profile.Document);
        ApplyProfile(profile.Document, release, progress, reviewedProfile);
    }

    internal static void ApplyProfile(JsonObject candidate, SetupRelease release, IProgress<string>? progress = null, string? reviewedProfile = null)
    {
        var change = ProfileChange(release);
        using (MaintenanceStop.StartLock())
        {
            if (reviewedProfile != null && SetupRelease.Active != release)
                throw new InvalidOperationException("The active release changed. Reload settings to review it.");
            change.Prepare(reviewedProfile);
            // The settings transaction now owns the restart after bundle maintenance.
            if (MaintenanceStop.Matches(release.Id)) MaintenanceStop.Clear();
        }
        change.Apply(candidate, progress);
    }

    static SettingsChange ProfileChange(SetupRelease release) => new(SetupInstallation.ProfilePath, RollbackPath,
        UpgradeCoordinator.StopRuntime, progress => RestartWith(release, progress));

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
        ProfileChange(release).Restore(null);
    }

    // The caller holds the maintenance lock across prepare, apply, and rollback.
    // Keep the journal until the selected profile has passed deployment readiness.
    internal sealed record SettingsChange(string Profile, string Journal, Action Stop, Action<IProgress<string>?> Restart)
    {
        internal void Prepare(string? reviewed)
        {
            string current = File.ReadAllText(Profile);
            if (reviewed != null && current != reviewed)
                throw new InvalidOperationException("The installed settings changed while this page was open. Reload settings to review the current values.");
            Installation.Write(Journal, current);
        }

        internal void Apply(JsonObject candidate, IProgress<string>? progress)
        {
            try
            {
                progress?.Report("Stopping the current RokoRAG session…");
                Stop();
                progress?.Report("Saving settings and starting RokoRAG…");
                Installation.Write(Profile, candidate.ToJsonString());
                Restart(progress);
                File.Delete(Journal);
            }
            catch (Exception failure)
            {
                try { Restore(progress); }
                catch (Exception recovery)
                {
                    throw new InvalidOperationException($"Could not apply settings: {failure.Message}\n\nPrevious settings need recovery: {recovery.Message}", recovery);
                }
                throw new InvalidOperationException($"The previous settings were restored. {failure.Message}", failure);
            }
        }

        internal void Restore(IProgress<string>? progress)
        {
            progress?.Report("Stopping RokoRAG to restore the previous settings…");
            Stop();
            Installation.Write(Profile, File.ReadAllText(Journal));
            progress?.Report("Restarting with the previous settings…");
            Restart(progress == null ? null : new RecoveryProgress(progress));
            File.Delete(Journal);
        }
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
