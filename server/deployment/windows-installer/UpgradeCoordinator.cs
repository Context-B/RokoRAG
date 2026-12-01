using System.IO;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// The on-disk stage is written before crossing a boundary that changes the
// installed release. Recovery can therefore decide whether to restore or
// finish publishing without guessing from process state.
internal static partial class UpgradeCoordinator
{
    internal sealed record Transaction(Guid Id, SetupRelease? Previous, SetupRelease Target, string Phase, string? Failure = null,
        MigrationConflict? ReviewedMigration = null, bool BackupRestore = false, bool RestartOnRollback = true)
    {
        internal string To => Target.Id;
    }

    static string Journal => Path.Combine(SetupInstallation.Root, "update.json");
    internal static Transaction? Pending => File.Exists(Journal)
        ? JsonSerializer.Deserialize<Transaction>(File.ReadAllText(Journal)) ?? throw new InvalidDataException("The update record is invalid.")
        : null;

    internal static (SetupRelease Previous, SetupRelease Target) CheckRelease()
    {
        var previous = SetupRelease.Active
            ?? throw new InvalidOperationException("This installation was created before coordinated Windows updates were available.");
        var incoming = SetupRelease.Incoming;
        CheckUpgradeVersions(previous.Version, incoming.Version);
        return (previous, incoming);
    }

    // Recovery snapshots the customer's actual release. No intermediate
    // installer is needed to supply rollback files or database migrations.
    internal static void CheckUpgradeVersions(string installed, string incoming)
    {
        if (Version.Parse(incoming) <= Version.Parse(installed))
            throw new InvalidOperationException($"Release {installed} is already installed. To update, open a setup package newer than {installed} (this package is {incoming}).");
    }

    internal static long BackupBytes()
    {
        var (installation, storage) = Storage();
        return TreeSize(installation.State) + TreeSize(storage);
    }

    static (Installation Installation, string Storage) Storage()
    {
        var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
        var installation = SetupInstallation.Open();
        string storage = Path.Combine(profile.Storage, profile.Name);
        var recorded = File.ReadAllText(Path.Combine(installation.State, "storage.txt"));
        if (!string.Equals(recorded, storage, StringComparison.OrdinalIgnoreCase) ||
            !File.Exists(Path.Combine(storage, "storage.vhdx")))
            throw new InvalidDataException("The installation's saved WSL storage does not match its deployment profile.");
        return (installation, storage);
    }

    static long TreeSize(string path) => RecoveryFiles.Files(new DirectoryInfo(path)).Sum(file => file.Length);

    static void CheckSpace(string state, string storage, long staging, long images)
    {
        // Reserve a snapshot and a separate restore copy, plus space to stage
        // registry images before stopping the active deployment.
        long stateBytes = checked(2 * TreeSize(state) + staging);
        long storageBytes = checked(2 * TreeSize(storage) + images);
        WindowsDisk.Require(state, stateBytes);
        WindowsDisk.Require(storage, WindowsDisk.RequiredData(state, storage, stateBytes, storageBytes));
    }

    internal static void Execute(IProgress<string> progress, Func<string, MachineBroker> requestApproval,
        SetupInstallation.Resources? resources = null)
    {
        using var operation = new FileStream(Path.Combine(SetupInstallation.Root, "update.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        if (AdvancedConfiguration.Pending)
            throw new InvalidOperationException("Recover the previous configuration before updating.");
        if (Pending is { } interrupted)
        {
            if (interrupted.BackupRestore) throw new InvalidOperationException("Select Resume recovery in Setup to finish the database restore.");
            if (interrupted.ReviewedMigration != null)
            {
                RecoverIncomplete(interrupted, progress);
                return;
            }
            if (MaintenanceStop.Matches(interrupted.Previous!.Id)) MaintenanceStop.Clear();
            using var broker = interrupted.Phase == "quiescing" ? null : requestApproval("recover the Native file service");
            Recover(interrupted, broker, progress);
            return;
        }

        var (previous, incoming) = CheckRelease();
        WindowsHost.Check();
        bool installerStopped = MaintenanceStop.Matches(previous.Id);
        string initialStage = SetupInstallation.CurrentStatus().Stage;
        bool offline = installerStopped || (initialStage == "stopped" && !SetupInstallation.IsRunning());
        if (!offline && initialStage != "ready")
            throw new InvalidOperationException("Start the installed release from RokoRAG Control and wait for it to become ready before updating.");
        if (!SetupInstallation.WslReady()) throw new InvalidOperationException("The required WSL components must be available before updating.");
        var (installation, storage) = Storage();
        var selected = resources ?? SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(SetupInstallation.ProfilePath));
        var estimate = InstallationSpace.Estimate(selected);
        CheckSpace(installation.State, storage, estimate.StagingBytes, estimate.DataBytes(selected.DoclingGpu, selected.FastEmbedGpu));
        previous.Verify();
        progress.Report("Staging and verifying the incoming release files…");
        incoming.Stage();
        var identity = JsonNode.Parse(File.ReadAllText(Path.Combine(installation.State, "identity", "identity.json")));
        if (identity?["pending"] != null || !Guid.TryParse((string?)identity?["controller_id"], out var controller))
            throw new InvalidDataException("Verify the installed Native pairing before updating.");
        progress.Report(offline ? "Preparing the release images…" :
            "Preparing the release images. The current release is still running.");
        string originalProfile = File.ReadAllText(SetupInstallation.ProfilePath);
        string candidateProfile;
        using (offline ? MaintenanceStop.StartLock() : null)
        {
            if (offline) SetupInstallation.CheckSessionName();
            var profile = DeploymentProfile.Parse(originalProfile);
            resources?.Apply(profile.Document);
            DeploymentProfile.EnableChatClientServices(profile.Document["settings"]!.AsObject());
            // Apply exactly the migrated settings that passed target-release preflight.
            candidateProfile = profile.Document.ToJsonString();
            var preview = Path.Combine(SetupInstallation.Root, $"update-preview-{Guid.NewGuid():N}.json");
            try
            {
                Installation.Write(preview, candidateProfile);
                new Installation(DeploymentProfile.Read(preview), preview, incoming.Payload, incoming.Payload).CheckUpgradeImages(progress, offline);
            }
            finally { File.Delete(preview); }
        }
        // The release and its images are now on disk. Recalculate recovery
        // space against the enlarged VHDX without reserving the images twice.
        CheckSpace(installation.State, storage, 0, 0);
        using var machine = requestApproval("update the Native file service");
        machine.Run(new { operation = "native-upgrade-check", controller });
        Transaction update;
        using (var startLock = new FileStream(Path.Combine(SetupInstallation.Root, "start.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
        {
            if (SetupRelease.Active != previous || (installerStopped && !MaintenanceStop.Matches(previous.Id)) ||
                File.ReadAllText(SetupInstallation.ProfilePath) != originalProfile ||
                (offline ? SetupInstallation.IsRunning() : SetupInstallation.CurrentStatus().Stage != "ready"))
                throw new InvalidOperationException("The active installation changed during preflight. Refresh Setup and retry.");
            update = Save(new Transaction(Guid.NewGuid(), previous, incoming, "quiescing"));
        }

        try
        {
            if (installerStopped) MaintenanceStop.Clear();
            progress.Report("Stopping the current release and taking a verified recovery copy…");
            StopRuntime();
            var snapshot = TakeSnapshot(update, installation.State, storage);

            update = Save(update with { Phase = "native" });
            progress.Report("Updating and verifying the Windows Native service…");
            machine.Run(new { operation = "native-upgrade", id = update.Id, controller });
            update = Save(update with { Phase = "candidate" });
            if (File.ReadAllText(snapshot.Profile) != originalProfile)
                throw new InvalidOperationException("The deployment settings changed after preflight. Retry the update with the saved settings.");
            Installation.Write(SetupInstallation.ProfilePath, candidateProfile);
            progress.Report("Migrating the encrypted database and checking the new release in maintenance mode…");
            SetupInstallation.Start(new(), incoming, maintenance: true);
            WaitFor("candidate-ready", progress);

            // Once ingress can be opened, users may make new writes. Recovery
            // from this point always completes the commit, even after a reboot.
            update = Save(update with { Phase = "committed" });
            progress.Report("Opening access to the updated Console…");
            Recover(update, machine, progress);
        }
        catch (Exception failure)
        {
            if (update.Phase == "committed") throw new InvalidOperationException(
                $"The update was committed, but the Console still needs to start. Select Resume update. {failure.Message}", failure);
            update = Save(update with { Failure = failure.Message });
            try { Recover(update, machine, progress); }
            catch (Exception recovery)
            {
                throw new InvalidOperationException($"Update failed: {failure.Message}\n\nRecovery needs attention: {recovery.Message}", recovery);
            }
            throw new InvalidOperationException($"The update failed and the previous release was restored. {failure.Message}", failure);
        }
    }

    static (string State, string Storage, string Profile) ApplicationSnapshot(Transaction update, string storage)
    {
        string directory = Path.Combine(SetupInstallation.Root, "recovery", update.Id.ToString("N"));
        string disk = Path.Combine(Path.GetDirectoryName(storage)!, ".rokorag-recovery-" + update.Id.ToString("N"));
        return (Path.Combine(directory, "state"), disk, Path.Combine(directory, "deployment.json"));
    }

    static (string State, string Storage, string Profile) TakeSnapshot(Transaction update, string state, string storage)
    {
        var snapshot = ApplicationSnapshot(update, storage);
        RecoveryFiles.CopyTree(state, snapshot.State);
        RecoveryFiles.CopyTree(storage, snapshot.Storage);
        CopyVerified(SetupInstallation.ProfilePath, snapshot.Profile);
        return snapshot;
    }

    static void CopyVerified(string from, string to)
    {
        File.Copy(from, to);
        using var original = File.OpenRead(from);
        using var copied = File.OpenRead(to);
        if (!System.Security.Cryptography.SHA256.HashData(original).AsSpan()
            .SequenceEqual(System.Security.Cryptography.SHA256.HashData(copied)))
            throw new IOException($"Recovery copy failed verification for {Path.GetFileName(from)}.");
    }

    static void Recover(Transaction update, MachineBroker? machine, IProgress<string> progress)
    {
        if (update.Phase == "committed")
        {
            update.Target.Activate();
            machine!.Run(new { operation = "native-commit", id = update.Id });
            if (SetupInstallation.IsRunning())
            {
                if (SetupInstallation.CurrentStatus().Stage == "candidate-ready") SetupInstallation.Publish();
            }
            else SetupInstallation.Start(new(), update.Target);
            WaitFor("ready", progress);
            File.Delete(Journal);
            return;
        }

        progress.Report("Recovering the previous release…");
        if (update.Phase != "restored")
        {
            if (update.Phase is "native" or "candidate" or "restoring")
            {
                // Disallow a candidate that was still launching when the
                // previous coordinator exited from acquiring the WSL storage.
                update = Save(update with { Phase = "restoring" });
                StopRuntime();
                var installation = SetupInstallation.Open();
                var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
                string storage = Path.Combine(profile.Storage, profile.Name);
                var snapshot = ApplicationSnapshot(update, storage);
                machine!.Run(new { operation = "native-restore", id = update.Id });
                RecoveryFiles.RestoreTree(snapshot.Storage, storage);
                RecoveryFiles.RestoreTree(snapshot.State, installation.State);
                Installation.Write(SetupInstallation.ProfilePath, File.ReadAllText(snapshot.Profile));
            }
            else StopRuntime();
            update = Save(update with { Phase = "restored" });
        }
        update.Previous!.Activate();
        machine?.Run(new { operation = "native-commit", id = update.Id });
        SetupInstallation.Start(new(), update.Previous);
        WaitFor("ready", progress);
        File.Delete(Journal);
        progress.Report("The previous release is running. You can open the Console or retry the update.");
    }

    static Transaction Save(Transaction update)
    {
        Installation.Write(Journal, JsonSerializer.Serialize(update));
        return update;
    }

    internal static void StopRuntime()
    {
        SetupInstallation.Stop();
        // A graceful stop drains PostgreSQL and releases the WSL VHDX.
        var deadline = DateTime.UtcNow.AddMinutes(5);
        while (SetupInstallation.IsRunning() && DateTime.UtcNow < deadline) Thread.Sleep(500);
        if (SetupInstallation.IsRunning()) throw new TimeoutException("The WSL deployment did not stop. Its storage was not copied.");
        SetupInstallation.CheckSessionName();
    }

    internal static void WaitFor(string expected, IProgress<string>? progress = null)
    {
        // Cold image pulls and model initialization can dominate startup.
        var deadline = DateTime.UtcNow.AddMinutes(45);
        string? previous = null;
        do
        {
            var status = SetupInstallation.CurrentStatus();
            if (status.Stage == expected) return;
            if (status.Stage is "failed" or "stopped") throw new InvalidOperationException(status.Error ?? "The WSL deployment stopped before it was ready.");
            var detail = status.Activity ?? (status.Stage switch
                {
                    "pairing" => "Verifying the existing Native pairing…",
                    "images" => "Getting the application images for the WSL session…",
                    "database" => "Opening the encrypted database…",
                    "migration" => "Migrating the encrypted database…",
                    "administrator" => "Configuring administrator sign-in…",
                    "services" => "Verifying application services…",
                    "candidate-ready" or "publishing" => "Opening access to the updated Console…",
                    "verifying" => "Checking the new release over local HTTPS…",
                    _ => "Starting the updated release…"
                });
            if (detail != previous)
            {
                previous = detail;
                progress?.Report(detail);
            }
            Thread.Sleep(700);
        } while (DateTime.UtcNow < deadline);
        throw new TimeoutException($"The release did not report {expected} within 45 minutes. Last activity: {previous}");
    }
}
