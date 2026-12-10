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
        int RecoveryFormat = 1)
    {
        internal string To => Target.Id;
    }

    static string Journal => Path.Combine(SetupInstallation.Root, "update.json");
    internal static bool HasJournal => File.Exists(Journal);
    internal static Transaction? Pending
    {
        get
        {
            if (!File.Exists(Journal)) return null;
            return ReadTransaction(File.ReadAllText(Journal));
        }
    }

    internal static Transaction ReadTransaction(string json)
    {
        var record = JsonNode.Parse(json);
        if ((int?)record?["RecoveryFormat"] != 1)
            throw new InvalidDataException("Finish the pending maintenance operation with the setup version that started it.");
        return record.Deserialize<Transaction>() ?? throw new InvalidDataException("The update record is invalid.");
    }
    internal static (SetupRelease Previous, SetupRelease Target) CheckRelease()
    {
        var previous = SetupRelease.Active
            ?? throw new InvalidOperationException("This installation was created before coordinated Windows updates were available.");
        var incoming = SetupRelease.Incoming;
        var installed = JsonNode.Parse(File.ReadAllText(Path.Combine(previous.Payload, "release-manifest.json")));
        if ((string?)installed?["imageDelivery"] != "registry-v1")
            throw new InvalidOperationException("This release requires a fresh installation. The existing installation predates registry delivery.");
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
        // the stopped volumes are archived for rollback.
        internal long Peak => checked(Staging + Images + Math.Max(Temporary, Pulls + Snapshot));
        internal string Report => $"{Drive}  {Available / 1e9:N2} GB free, {Peak / 1e9:N2} GB peak during " +
            (Temporary > Pulls + Snapshot ? "image import" : "rollback preparation") +
            $"\nRelease staging {Staging / 1e9:N2} GB · temporary import {Temporary / 1e9:N2} GB · " +
            $"estimated image growth {(Images + Pulls) / 1e9:N2} GB · volume and configuration backups {Snapshot / 1e9:N2} GB" +
            (Peak > Available ? $"\nFree another {Math.Ceiling((Peak - Available) / 1e7) / 100:N2} GB."
                : $"\nRemaining at estimated peak: {(Available - Peak) / 1e9:N2} GB.");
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

    static DriveBudget[] Budget(string state, string storage, long staging, long temporary, long growth, long pulls, long candidate = 0, long volumeBytes = 0)
    {
        return PlanDrives(Path.GetPathRoot(state)!, Path.GetPathRoot(storage)!,
            checked(TreeSize(state) + new FileInfo(SetupInstallation.ProfilePath).Length), volumeBytes,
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
            long snapshot = setup ? checked(stateBytes + dataBytes) : 0;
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
        var installed = SetupInstallation.Open(CheckRelease().Previous.Payload);
        long staging = InstallationSpace.StagingRequirement(incoming, 0);
        var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
        resources?.Apply(profile.Document);
        DeploymentProfile.EnableUpdateServices(profile.Document);
        var preview = Path.Combine(SetupInstallation.Root, $"update-preview-{Guid.NewGuid():N}.json");
        try
        {
            Installation.Write(preview, profile.Document.ToJsonString());
            bool offline = !SetupInstallation.IsRunning();
            using var startLock = offline ? MaintenanceStop.StartLock() : null;
            if (offline) SetupInstallation.CheckSessionName();
            DriveBudget[] drives = [];
            new Installation(DeploymentProfile.Read(preview), preview, source, source).CheckUpgradeImages(null, offline,
                (temporary, growth, pulls) => drives = Budget(installation.State, storage, staging, temporary, growth, pulls, volumeBytes: installed.RecoveryBytes()),
                estimateOnly: true);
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
        var priorInstallation = SetupInstallation.Open(previous.Payload);
        using (offline ? MaintenanceStop.StartLock() : null)
            priorInstallation.CheckUpgradeImages(progress, offline);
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
            DeploymentProfile.EnableUpdateServices(profile.Document);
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
            if (!offline) DrainForUpdate(progress, (string)priorInstallation.Plan()["services"]!["console"]!["image"]!);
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

    static (string State, string Volumes, string Profile) ApplicationSnapshot(Transaction update)
    {
        string directory = Path.Combine(SetupInstallation.Root, "recovery", update.Id.ToString("N"));
        return (Path.Combine(directory, "state"), Path.Combine(directory, "volumes"), Path.Combine(directory, "deployment.json"));
    }

    static (string State, string Volumes, string Profile) TakeSnapshot(Transaction update, string state, string storage)
    {
        var snapshot = ApplicationSnapshot(update);
        CheckSpace(state, storage, 0, 0);
        var hashes = new Dictionary<string, string>();
        Installation.EnsurePrivateState(Path.GetDirectoryName(snapshot.Profile)!);
        RecoveryFiles.CopyTree(state, snapshot.State, (file, hash) =>
            hashes.Add("state/" + Path.GetRelativePath(snapshot.State, file), hash));
        Installation.EnsurePrivateState(snapshot.Volumes);
        var deployment = SetupInstallation.Open((update.Previous ?? update.Target).Payload);
        deployment.WithRecoverySession((commands, image) =>
        {
            Require(PlanDrives(Path.GetPathRoot(state)!, Path.GetPathRoot(storage)!, 0, deployment.RecoveryBytes(commands, image),
                0, 0, 0, 0, root => new DriveInfo(root).AvailableFreeSpace));
            string ledger = Path.Combine(snapshot.State, "runtime.json");
            var identity = File.Exists(ledger) ? JsonNode.Parse(File.ReadAllText(ledger)) : null;
            if (update.Previous != null && identity?["database"] == null)
                throw new DatabaseIdentityFailure();
            Installation.TransferVolumes(commands, SetupInstallation.Name, image, snapshot.Volumes, restore: false,
                ledger: identity);
        });
        foreach (var file in RecoveryFiles.Files(new DirectoryInfo(snapshot.Volumes)))
            hashes.Add("storage/" + Path.GetRelativePath(snapshot.Volumes, file.FullName), Hash(file.FullName));
        CopyVerified(SetupInstallation.ProfilePath, snapshot.Profile);
        hashes.Add("profile", Hash(snapshot.Profile));
        if (update.ReviewedMigration != null)
        {
            CopyVerified(SetupInstallation.StatePath, snapshot.Profile + ".status");
            hashes.Add("status", Hash(snapshot.Profile + ".status"));
        }
        Installation.Write(snapshot.Profile + ".inventory", JsonSerializer.Serialize(hashes));
        return snapshot;
    }

    static string Hash(string path)
    {
        using var stream = File.OpenRead(path);
        return Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(stream));
    }

    // Validate every saved file before changing any live volume or credentials.
    internal static void VerifySnapshot((string State, string Volumes, string Profile) snapshot)
    {
        if (!File.Exists(Path.Combine(snapshot.Volumes, "volumes.json")) ||
            !File.Exists(Path.Combine(snapshot.State, "storage.txt")))
            throw new InvalidDataException("The volume or configuration backup is incomplete.");

        var hashes = JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(snapshot.Profile + ".inventory"))
            ?? throw new InvalidDataException("The rollback file inventory is missing.");
        void Verify(string name, string path)
        {
            if (!hashes.Remove(name, out var expected) || expected != Hash(path))
                throw new InvalidDataException($"Rollback snapshot verification failed for {name}.");
        }
        Verify("profile", snapshot.Profile);
        if (hashes.ContainsKey("status")) Verify("status", snapshot.Profile + ".status");
        foreach (var (prefix, path) in new[] { ("storage/", snapshot.Volumes), ("state/", snapshot.State) })
            foreach (var file in RecoveryFiles.Files(new DirectoryInfo(path)))
                Verify(prefix + Path.GetRelativePath(path, file.FullName), file.FullName);
        if (hashes.Count != 0) throw new InvalidDataException("Files are missing from the volume and configuration backups.");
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

    static void RestoreSnapshot(Transaction update, Action? restoreNative = null)
    {
        var snapshot = ApplicationSnapshot(update);
        VerifySnapshot(snapshot);
        var profile = DeploymentProfile.Read(snapshot.Profile);
        string storage = Path.Combine(profile.Storage, profile.Name);
        if (!string.Equals(File.ReadAllText(Path.Combine(snapshot.State, "storage.txt")), storage, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The saved rollback storage does not match the recovery profile.");
        if (update.ReviewedMigration is { } review)
            CheckIdentity(review, JsonNode.Parse(File.ReadAllText(Path.Combine(snapshot.State, "runtime.json")))!.AsObject());
        var release = update.Previous ?? update.Target;
        var installation = new Installation(profile, snapshot.Profile, release.Payload, release.Payload);
        restoreNative?.Invoke();
        installation.WithRecoverySession((commands, image) =>
            Installation.TransferVolumes(commands, profile.Name, image, snapshot.Volumes, restore: true));
        RestoreConfiguration(snapshot.State, snapshot.Profile, installation.State, SetupInstallation.ProfilePath,
            update.ReviewedMigration == null ? null : SetupInstallation.StatePath);
    }

    internal static void RestoreConfiguration(string stateCopy, string profileCopy, string state, string profile, string? status)
    {
        RecoveryFiles.RestoreTree(stateCopy, state);
        Installation.Write(profile, File.ReadAllText(profileCopy));
        if (status != null) Installation.Write(status, File.ReadAllText(profileCopy + ".status"));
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
                RestoreSnapshot(update, () => machine!.Run(new { operation = "native-restore", id = update.Id }));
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
        string path = Path.GetDirectoryName(ApplicationSnapshot(update).Profile)!;
        if (Directory.Exists(path))
        {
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
        if (SetupInstallation.IsRunning()) throw new TimeoutException("The WSL deployment is still running. Recovery requires its writers to stop.");
        SetupInstallation.CheckSessionName();
    }

    static void DrainForUpdate(IProgress<string> progress, string consoleImage)
    {
        string owner = SetupInstallation.Name;
        var engine = new Commands(owner);
        progress.Report("Closing ingress and waiting for in-flight jobs to finish…");
        foreach (string service in new[] { "mcp-tunnel-manager", "mcp-claude", "mcp-direct", "traefik" })
        {
            string name = owner + "-" + service;
            var container = engine.Inspect("container", name);
            if (container == null) continue;
            var labels = container["Config"]?["Labels"];
            if ((string?)labels?["rokorag.installation"] != owner || (string?)labels?["rokorag.service"] != service)
                throw new InvalidDataException($"Cannot verify ownership of {name} before maintenance.");
            if ((bool?)container["State"]?["Running"] == true)
                engine.Wsl("container", "stop", name);
        }
        // Unacknowledged deliveries still belong to active consumers. Queued
        // messages stay in the stopped broker and remain in its persistent volume.
        while (true)
        {
            var result = engine.Wsl("exec", owner + "-rabbitmq", "rabbitmqctl", "-q", "list_queues",
                "--formatter", "json", "name", "messages_unacknowledged");
            var queues = JsonNode.Parse(result)!.AsArray();
            long inFlight = queues.Where(queue => ((string)queue!["name"]!).StartsWith("rokorag.", StringComparison.Ordinal))
                .Sum(queue => (long)queue!["messages_unacknowledged"]!);
            if (inFlight == 0 && Installation.ExportIdle(engine, owner, consoleImage)) return;
            progress.Report(inFlight > 0 ? $"Waiting for {inFlight} in-flight queue deliveries. Last checked at {DateTime.Now:T}."
                : $"Waiting for backup or delivery to finish. Last checked at {DateTime.Now:T}.");
            Thread.Sleep(TimeSpan.FromSeconds(2));
        }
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
