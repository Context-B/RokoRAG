using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// An incomplete installation has durable customer data but no active release to
// restart on rollback. Journal the same offline snapshot boundary as an upgrade.
internal static partial class UpgradeCoordinator
{
    internal static bool CanReview(SetupInstallation.Status status) =>
        status is { Stage: "failed", Migration: not null, ActiveReleasePresent: false, ReadyMarkerPresent: false }
        && status.GuardRelease == SetupRelease.Incoming.Id && SetupRelease.Active == null
        && !File.Exists(SetupInstallation.CompletedPath);

    internal static string LastCandidateStatus => Path.Combine(SetupInstallation.Root, "last-incomplete-candidate.json");

    internal static void CheckIdentity(MigrationConflict review, JsonObject ledger)
    {
        if (!Guid.TryParse(review.InstallationId, out _) || string.IsNullOrWhiteSpace(review.VolumeCreated) ||
            string.IsNullOrWhiteSpace(review.Saved) || review.Saved == review.Incoming ||
            (string?)ledger["migration"] != review.Saved || (string?)ledger["database"] != review.Volume ||
            (string?)ledger["id"] != review.InstallationId || (string?)ledger["databaseCreated"] != review.VolumeCreated)
            throw new InvalidDataException("The saved database identity or migration changed. Check the deployment profile and original WSL storage before retrying.");
    }

    internal static void RunIncomplete(SetupInstallation.Status reviewed, InstallInputs inputs, IProgress<string> progress)
    {
        using var operation = new FileStream(Path.Combine(SetupInstallation.Root, "update.lock"), FileMode.OpenOrCreate,
            FileAccess.ReadWrite, FileShare.None);
        if (!CanReview(reviewed) || Pending != null || AdvancedConfiguration.Pending || MaintenanceStop.Pending)
            throw new InvalidOperationException("The installation changed. Reopen Setup and review recovery again.");
        var (installation, storage) = Storage();
        var target = SetupRelease.Incoming.Stage();
        var review = reviewed.Migration!;
        Transaction update;
        using (MaintenanceStop.StartLock())
        {
            if (SetupInstallation.IsRunning() || SetupInstallation.CurrentStatus() != reviewed || !CanReview(reviewed))
                throw new InvalidOperationException("The installation is no longer stopped at the reviewed migration. Refresh Setup before retrying.");
            SetupInstallation.CheckSessionName();
            CheckIdentity(review, JsonNode.Parse(File.ReadAllText(Path.Combine(installation.State, "runtime.json")))!.AsObject());
            CheckSpace(installation.State, storage, 0, 0);
            update = Save(new(Guid.NewGuid(), null, target, "quiescing", ReviewedMigration: review));
        }
        try
        {
            progress.Report("Copying and verifying the stopped database, deployment state and settings…");
            var snapshot = TakeSnapshot(update, installation.State, storage);
            CopyVerified(SetupInstallation.StatePath, snapshot.Profile + ".status");
            update = Save(update with { Phase = "candidate", HasSnapshotInventory = true });
            SetupInstallation.Start(inputs, target, maintenance: true);
            WaitFor("candidate-ready", progress);
            update = Save(update with { Phase = "committed" });
        }
        catch (Exception error)
        {
            update = Save(update with { Failure = error.Message });
            RecoverIncomplete(update, progress);
            throw new InvalidOperationException($"Recovery stopped. The incomplete installation was preserved. {error.Message}", error);
        }
        RecoverIncomplete(update, progress);
    }

    static void RecoverIncomplete(Transaction update, IProgress<string> progress)
    {
        if (update.Phase == "committed")
        {
            // Candidate readiness was verified and saved before allowing writes.
            if (SetupInstallation.IsRunning())
            {
                if (SetupInstallation.CurrentStatus().Stage == "candidate-ready") SetupInstallation.Publish();
            }
            else SetupInstallation.Start(new(), update.Target);
            WaitFor("ready", progress);
            File.Delete(Journal);
            return;
        }
        if (update.Phase is "candidate" or "restoring")
        {
            if (update.Phase == "candidate")
            {
                Installation.Write(LastCandidateStatus, JsonSerializer.Serialize(SetupInstallation.CurrentStatus()));
                update = Save(update with { Phase = "restoring" });
            }
            progress.Report("Restoring the incomplete installation from its verified recovery copy…");
            StopRuntime();
            // Derive the rollback location from the verified original, even
            // when the candidate profile is damaged or a restore was interrupted.
            string profileCopy = Path.Combine(SetupInstallation.Root, "recovery", update.Id.ToString("N"), "deployment.json");
            var profile = DeploymentProfile.Read(profileCopy);
            string storage = Path.Combine(profile.Storage, profile.Name);
            var snapshot = ApplicationSnapshot(update, storage);
            VerifySnapshot(update, snapshot);
            if (!string.Equals(File.ReadAllText(Path.Combine(snapshot.State, "storage.txt")), storage, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("The saved recovery disk location does not match the snapshot profile. The disk has been preserved.");
            CheckIdentity(update.ReviewedMigration!, JsonNode.Parse(File.ReadAllText(Path.Combine(snapshot.State, "runtime.json")))!.AsObject());
            var original = new Installation(profile, profileCopy, update.Target.Payload, update.Target.Payload);
            RestoreIncompleteSnapshot(snapshot.State, snapshot.Storage, snapshot.Profile, original.State,
                storage, SetupInstallation.ProfilePath, SetupInstallation.StatePath);
        }
        else if (update.Phase != "quiescing") throw new InvalidDataException("Unrecognized incomplete recovery phase.");
        File.Delete(Journal);
    }

    internal static void RestoreIncompleteSnapshot(string stateCopy, string diskCopy, string profileCopy,
        string state, string disk, string profile, string status)
    {
        RecoveryFiles.RestoreTree(diskCopy, disk);
        RecoveryFiles.RestoreTree(stateCopy, state);
        Installation.Write(profile, File.ReadAllText(profileCopy));
        Installation.Write(status, File.ReadAllText(profileCopy + ".status"));
    }
}
