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
        MigrationConflict? ReviewedMigration = null, bool BackupRestore = false, bool RestartOnRollback = true,
        bool HasSnapshotInventory = false)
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

    internal sealed record DriveBudget(string Drive, long Available, long Staging, long Temporary, long Images, long Pulls, long Snapshot)
    {
        // Release staging persists. The filtered archive has been removed by the time
        // the stopped (potentially enlarged) VHDX is copied for rollback.
        internal long Peak => checked(Staging + Images + Math.Max(Temporary, Pulls + Snapshot));
        internal string Report => $"{Drive}  {Available / 1e9:N2} GB free, {Peak / 1e9:N2} GB peak during " +
            (Temporary > Pulls + Snapshot ? "image import" : "rollback preparation") +
            $"\nRelease staging {Staging / 1e9:N2} GB · temporary import {Temporary / 1e9:N2} GB · " +
            $"estimated image growth {(Images + Pulls) / 1e9:N2} GB · rollback snapshot {Snapshot / 1e9:N2} GB" +
            (Peak > Available ? $"\nFree another {Math.Ceiling((Peak - Available) / 1e7) / 100:N2} GB." : "");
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

    static DriveBudget[] Budget(string state, string storage, long staging, long temporary, long growth, long pulls, long candidate = 0)
    {
        return PlanDrives(Path.GetPathRoot(state)!, Path.GetPathRoot(storage)!,
            checked(TreeSize(state) + new FileInfo(SetupInstallation.ProfilePath).Length), TreeSize(storage),
            staging, temporary, growth, pulls, root =>
            {
                var drive = new DriveInfo(root);
                if (!drive.IsReady || drive.DriveType != DriveType.Fixed)
                    throw new IOException($"Choose an accessible local fixed drive instead of {root}.");
                return drive.AvailableFreeSpace;
            }, candidate);
    }

    internal static DriveBudget[] PlanDrives(string stateDrive, string dataDrive, long stateBytes, long dataBytes,
        long staging, long temporary, long growth, long pulls, Func<string, long> available, long candidate = 0)
    {
        return new[] { stateDrive, dataDrive }.Distinct(StringComparer.OrdinalIgnoreCase).Select(root =>
        {
            bool data = root.Equals(dataDrive, StringComparison.OrdinalIgnoreCase);
            bool setup = root.Equals(stateDrive, StringComparison.OrdinalIgnoreCase);
            long snapshot = checked((setup ? stateBytes : 0) + (data ? dataBytes + growth + pulls : 0));
            return new DriveBudget(root, available(root), setup ? staging : 0, data ? temporary : 0,
                data ? growth : 0, data ? pulls + candidate : 0, snapshot);
        }).ToArray();
    }

    static void Require(DriveBudget[] drives)
    {
        if (drives.Any(d => d.Peak > d.Available))
            throw new IOException(string.Join("\n\n", drives.Select(d => d.Report)));
    }

    static void CheckSpace(string state, string storage, long staging, long candidate) =>
        Require(Budget(state, storage, staging, 0, 0, 0, candidate));

    internal static DriveBudget[] ReviewSpace(SetupInstallation.Resources? resources)
    {
        using var operation = MaintenanceStop.UpdateLock();
        return EstimateUpdate(resources);
    }

    static DriveBudget[] EstimateUpdate(SetupInstallation.Resources? resources)
    {
        var (installation, storage) = Storage();
        var incoming = SetupRelease.Incoming;
        string source = Directory.Exists(incoming.DirectoryPath) ? incoming.Payload : SetupInstallation.Source;
        var media = incoming.ArchiveFile(source);
        long staging = InstallationSpace.StagingRequirement(incoming, media?.Length ?? 0);
        var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
        resources?.Apply(profile.Document);
        DeploymentProfile.EnableChatClientServices(profile.Document["settings"]!.AsObject());
        var preview = Path.Combine(SetupInstallation.Root, $"update-preview-{Guid.NewGuid():N}.json");
        try
        {
            Installation.Write(preview, profile.Document.ToJsonString());
            bool offline = !SetupInstallation.IsRunning();
            using var startLock = offline ? MaintenanceStop.StartLock() : null;
            if (offline) SetupInstallation.CheckSessionName();
            DriveBudget[] drives = [];
            new Installation(DeploymentProfile.Read(preview), preview, source, source).CheckUpgradeImages(null, offline,
                (temporary, growth, pulls) => drives = Budget(installation.State, storage, staging, temporary, growth, pulls),
                estimateOnly: true, media: media?.FullName);
            return drives;
        }
        finally { File.Delete(preview); }
    }

    internal static void Execute(IProgress<string> progress, Func<string, MachineBroker> requestApproval,
        SetupInstallation.Resources? resources = null, Action<DriveBudget[]>? reportSpace = null)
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
            using var broker = interrupted.Phase is "quiescing" or "cleanup" ? null : requestApproval("recover the Native file service");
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
        void Check(DriveBudget[] drives)
        {
            reportSpace?.Invoke(drives);
            Require(drives);
        }
        Check(EstimateUpdate(resources));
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
                new Installation(DeploymentProfile.Read(preview), preview, incoming.Payload, incoming.Payload).CheckUpgradeImages(progress, offline,
                    (temporary, growth, pulls) => Check(Budget(installation.State, storage, 0, temporary, growth, pulls)));
            }
            finally { File.Delete(preview); }
        }
        // The release and its images are now on disk. Recalculate recovery
        // space against the enlarged VHDX without reserving the images twice.
        Check(Budget(installation.State, storage, 0, 0, 0, 0));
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

            update = Save(update with { Phase = "native", HasSnapshotInventory = true });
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
        CheckSpace(state, storage, 0, 0);
        var hashes = new Dictionary<string, string>();
        RecoveryFiles.CopyTree(state, snapshot.State, (file, hash) =>
            hashes.Add("state/" + Path.GetRelativePath(snapshot.State, file), hash));
        RecoveryFiles.CopyTree(storage, snapshot.Storage, (file, hash) =>
            hashes.Add("storage/" + Path.GetRelativePath(snapshot.Storage, file), hash));
        CopyVerified(SetupInstallation.ProfilePath, snapshot.Profile);
        hashes.Add("profile", Hash(snapshot.Profile));
        Installation.Write(snapshot.Profile + ".inventory", JsonSerializer.Serialize(hashes));
        return snapshot;
    }

    static string Hash(string path)
    {
        using var stream = File.OpenRead(path);
        return Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(stream));
    }

    // Check both trees before discarding either candidate. Older journals
    // predate the inventory and were published after copy verification.
    internal static void VerifySnapshot(Transaction transaction, (string State, string Storage, string Profile) snapshot)
    {
        if (!File.Exists(Path.Combine(snapshot.Storage, "storage.vhdx")) ||
            !File.Exists(Path.Combine(snapshot.State, "storage.txt")))
            throw new InvalidDataException("The rollback snapshot is incomplete.");
        if (!transaction.HasSnapshotInventory) return;
        var hashes = JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(snapshot.Profile + ".inventory"))
            ?? throw new InvalidDataException("The rollback file inventory is missing.");
        void Verify(string name, string path)
        {
            if (!hashes.Remove(name, out var expected) || expected != Hash(path))
                throw new InvalidDataException($"Rollback snapshot verification failed for {name}.");
        }
        Verify("profile", snapshot.Profile);
        foreach (var (prefix, path) in new[] { ("storage/", snapshot.Storage), ("state/", snapshot.State) })
            foreach (var file in RecoveryFiles.Files(new DirectoryInfo(path)))
                Verify(prefix + Path.GetRelativePath(path, file.FullName), file.FullName);
        if (hashes.Count != 0) throw new InvalidDataException("Files are missing from the rollback snapshot.");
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
        if (update.Phase == "cleanup")
        {
            FinishUpgrade(update);
            return;
        }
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
            FinishUpgrade(update);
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
                string profileCopy = Path.Combine(SetupInstallation.Root, "recovery", update.Id.ToString("N"), "deployment.json");
                var profile = DeploymentProfile.Read(profileCopy);
                var installation = new Installation(profile, profileCopy, update.Previous!.Payload, update.Previous.Payload);
                string storage = Path.Combine(profile.Storage, profile.Name);
                var snapshot = ApplicationSnapshot(update, storage);
                VerifySnapshot(update, snapshot);
                if (!string.Equals(File.ReadAllText(Path.Combine(snapshot.State, "storage.txt")), storage, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("The saved rollback storage does not match the recovery profile.");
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
        FinishUpgrade(update);
        progress.Report("The previous release is running. You can open the Console or retry the update.");
    }

    // Only release this transaction's snapshot after readiness. A reboot in
    // cleanup resumes deletion without replaying the database restore.
    static void FinishUpgrade(Transaction update)
    {
        if (update.Phase != "cleanup") Save(update with { Phase = "cleanup" });
        var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
        var snapshot = ApplicationSnapshot(update, Path.Combine(profile.Storage, profile.Name));
        foreach (var path in new[] { snapshot.Storage, Path.GetDirectoryName(snapshot.Profile)! })
        {
            if (!Directory.Exists(path)) continue;
            _ = RecoveryFiles.Files(new DirectoryInfo(path)).Count();
            Directory.Delete(path, recursive: true);
        }
        File.Delete(Journal);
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
