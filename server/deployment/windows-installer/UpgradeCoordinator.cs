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

    internal sealed record DriveBudget(string Drive, long Available, long Staging, int MissingImages, long PullBytes, long Snapshot, long Candidate)
    {
        // Pulls remain in the VHDX throughout rollback preparation. Count each persistent
        // allocation once, with one decimal 2 GB allowance per participating volume.
        internal const long Buffer = 2_000_000_000;
        internal long Peak => checked(Staging + PullBytes + Snapshot + Candidate + Buffer);
        internal string Report => $"{Drive}  {Available / 1e9:N2} GB free, {Peak / 1e9:N2} GB required at estimated peak" +
            $"\nRelease staging {Staging / 1e9:N2} GB · {MissingImages} missing images ({PullBytes / 1e9:N2} GB) · " +
            $"rollback backups {Snapshot / 1e9:N2} GB · buffer 2.00 GB" +
            (Candidate > 0 ? $" · database restore {Candidate / 1e9:N2} GB" : "") +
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

    static DriveBudget[] Budget(string state, string storage, long staging, int missing, long pulls, long candidate = 0, long volumeBytes = 0)
    {
        return PlanDrives(Path.GetPathRoot(state)!, Path.GetPathRoot(storage)!,
            checked(TreeSize(state) + new FileInfo(SetupInstallation.ProfilePath).Length), volumeBytes,
            staging, missing, pulls, root =>
            {
                var drive = new DriveInfo(root);
                if (!drive.IsReady || drive.DriveType != DriveType.Fixed)
                    throw new IOException($"Choose an accessible local fixed drive instead of {root}.");
                return drive.AvailableFreeSpace;
            }, candidate);
    }

    internal static DriveBudget[] PlanDrives(string stateDrive, string dataDrive, long stateBytes, long dataBytes,
        long staging, int missing, long pulls, Func<string, long> available, long candidate = 0)
    {
        return new[] { stateDrive, dataDrive }.Distinct(StringComparer.OrdinalIgnoreCase).Select(root =>
        {
            bool data = root.Equals(dataDrive, StringComparison.OrdinalIgnoreCase);
            bool setup = root.Equals(stateDrive, StringComparison.OrdinalIgnoreCase);
            long snapshot = setup ? checked(stateBytes + dataBytes) : 0;
            return new DriveBudget(root, available(root), setup ? staging : 0, data ? missing : 0,
                data ? pulls : 0, snapshot, data ? candidate : 0);
        }).ToArray();
    }

    static void Require(DriveBudget[] drives)
    {
        if (drives.Any(d => d.Peak > d.Available))
            throw new IOException(string.Join("\n\n", drives.Select(d => d.Report)));
    }

    static void CheckSpace(string state, string storage, long staging, long candidate) =>
        Require(Budget(state, storage, staging, 0, 0, candidate));

    internal sealed record UpdateReview(SetupRelease Previous, SetupRelease Target, string OriginalProfile,
        string CandidateProfile, string? LedgerHash, Guid Controller, Dictionary<string, string> TargetReferences,
        HashSet<string> InstalledImages, long RecoveryBytes, string Summary, DriveBudget[] Drives)
    {
        internal void RequireCurrent(SetupRelease previous, SetupRelease target, string original, string candidate,
            string? ledgerHash, Guid controller)
        {
            if (Previous != previous || Target != target || OriginalProfile != original || CandidateProfile != candidate ||
                LedgerHash != ledgerHash || Controller != controller)
                throw new InvalidOperationException("The release, settings, database record or Native pairing changed. Review the update again.");
        }
    }

    static Guid PairedController(string state)
    {
        var identity = JsonNode.Parse(File.ReadAllText(Path.Combine(state, "identity", "identity.json")));
        if (identity?["pending"] != null || !Guid.TryParse((string?)identity?["controller_id"], out var controller))
            throw new InvalidDataException("Verify the installed Native pairing before updating.");
        return controller;
    }

    internal static string DescribeChanges(JsonObject previous, JsonObject target, JsonObject oldManifest, JsonObject newManifest)
    {
        var oldServices = previous["services"]!.AsObject();
        var newServices = target["services"]!.AsObject();
        var details = new List<string>();
        void Describe(string label, IEnumerable<string> names)
        {
            var items = names.Order(StringComparer.Ordinal).ToArray();
            if (items.Length > 0) details.Add(label + ": " + string.Join(", ", items));
        }
        Describe("Added services", newServices.Where(p => !oldServices.ContainsKey(p.Key)).Select(p => p.Key));
        Describe("Changed services", newServices.Where(p => oldServices.ContainsKey(p.Key) &&
            !JsonNode.DeepEquals(p.Value, oldServices[p.Key])).Select(p => p.Key));
        Describe("Removed services", oldServices.Where(p => !newServices.ContainsKey(p.Key)).Select(p => p.Key));
        if (details.Count == 0) details.Add("Service definitions are unchanged.");
        var before = oldManifest["files"]!.AsObject();
        var after = newManifest["files"]!.AsObject();
        var changedFiles = before.Select(p => p.Key).Union(after.Select(p => p.Key))
            .Where(key => !JsonNode.DeepEquals(before[key], after[key])).ToArray();
        Describe("Changed migration files", changedFiles.Where(key => key.StartsWith("deployment/sql/migrations/", StringComparison.Ordinal)
            && key.EndsWith(".sql", StringComparison.Ordinal)).Select(key => key["deployment/sql/migrations/".Length..]));
        bool nativeChanged = !JsonNode.DeepEquals(oldManifest["native"], newManifest["native"]) ||
            changedFiles.Any(key => key.StartsWith("native/", StringComparison.Ordinal));
        details.Add(nativeChanged ? "The Native package changes." : "The Native package is unchanged.");
        return string.Join("\n", details);
    }

    internal static UpdateReview ReviewSpace(SetupInstallation.Resources? resources)
    {
        using var operation = MaintenanceStop.UpdateLock();
        var (installation, storage) = Storage();
        var (previous, incoming) = CheckRelease();
        string source = Directory.Exists(incoming.DirectoryPath) ? incoming.Payload : SetupInstallation.Source;
        if (!previous.MatchesManifest() || (source == incoming.Payload && !incoming.MatchesManifest()))
            throw new InvalidDataException("The staged release identity changed. Repair the installation before updating.");
        var installed = SetupInstallation.Open(previous.Payload);
        var oldPlan = installed.Plan();
        string ledgerPath = Path.Combine(installation.State, "runtime.json");
        string? ledgerHash = File.Exists(ledgerPath) ? Hash(ledgerPath) : null;
        var ledger = ledgerHash == null ? null : JsonNode.Parse(File.ReadAllText(ledgerPath));
        bool hasBaseline = Guid.TryParse((string?)ledger?["id"], out _) && (string?)ledger?["migration"] != null &&
            (string?)ledger?["databaseCreated"] != null;
        var installedImages = oldPlan["services"]!.AsObject().Select(p => (string)p.Value!["image"]!).ToHashSet();
        var status = SetupInstallation.CurrentStatus();
        if (status.Stage == "ready" && status.ImageReferences != null)
            installedImages.IntersectWith(status.ImageReferences.Values);
        if (!hasBaseline) installedImages.Clear();
        Guid controller = PairedController(installation.State);
        long staging = InstallationSpace.StagingRequirement(incoming, 0);
        string original = File.ReadAllText(SetupInstallation.ProfilePath);
        var profile = DeploymentProfile.Parse(original);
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
            var candidate = new Installation(DeploymentProfile.Read(preview), preview, source, source);
            var targetPlan = candidate.Plan();
            long recovery = 0;
            candidate.CheckUpgradeImages(null, offline, (count, bytes) =>
            {
                recovery = installed.RecoveryBytes(new Commands(profile.Name), (string)oldPlan["services"]!["postgres"]!["image"]!);
                drives = Budget(installation.State, storage, staging, count, bytes, volumeBytes: recovery);
            }, estimateOnly: true, targetPlan: targetPlan, installedImages: installedImages);
            static JsonObject Manifest(string root) => JsonNode.Parse(File.ReadAllText(Path.Combine(root, "release-manifest.json")))!.AsObject();
            return new(previous, incoming, original, profile.Document.ToJsonString(), ledgerHash, controller,
                targetPlan["services"]!.AsObject().ToDictionary(p => p.Key, p => (string)p.Value!["image"]!), installedImages, recovery,
                DescribeChanges(oldPlan, targetPlan, Manifest(previous.Payload), Manifest(source)) +
                (hasBaseline ? "" : "\nChecking all images because the installed database record is incomplete."), drives);
        }
        finally { File.Delete(preview); }
    }

    internal static void Execute(IProgress<string> progress, Func<string, MachineBroker> requestApproval,
        SetupInstallation.Resources? resources = null, Action<DriveBudget[]>? reportSpace = null,
        Func<string, bool>? confirmStop = null, UpdateReview? review = null)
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
        string originalProfile = File.ReadAllText(SetupInstallation.ProfilePath);
        var profile = DeploymentProfile.Parse(originalProfile);
        if (resources == null && profile.Document["wsl_containers"]?["postgres_memory_mib"] == null)
            throw new InvalidOperationException("Review and confirm the PostgreSQL memory budget before updating.");
        resources?.Apply(profile.Document);
        DeploymentProfile.EnableUpdateServices(profile.Document);
        string candidateProfile = profile.Document.ToJsonString();
        Guid controller = PairedController(installation.State);
        string ledgerPath = Path.Combine(installation.State, "runtime.json");
        review?.RequireCurrent(previous, incoming, originalProfile, candidateProfile,
            File.Exists(ledgerPath) ? Hash(ledgerPath) : null, controller);
        WindowsDisk.Require(SetupInstallation.Root, InstallationSpace.StagingRequirement(incoming, 0));
        previous.Verify();
        var priorInstallation = SetupInstallation.Open(previous.Payload);
        progress.Report("Staging and verifying the incoming release files…");
        incoming.Stage();
        progress.Report(offline ? "Preparing the release images…" :
            "Preparing the release images. The current release is still running.");
        using (offline ? MaintenanceStop.StartLock() : null)
        {
            if (offline) SetupInstallation.CheckSessionName();
            var preview = Path.Combine(SetupInstallation.Root, $"update-preview-{Guid.NewGuid():N}.json");
            try
            {
                Installation.Write(preview, candidateProfile);
                new Installation(DeploymentProfile.Read(preview), preview, incoming.Payload, incoming.Payload).CheckUpgradeImages(progress, offline,
                    (count, bytes) => Check(Budget(installation.State, storage, 0, count, bytes, volumeBytes: review?.RecoveryBytes ?? priorInstallation.RecoveryBytes())),
                    installedImages: review?.InstalledImages, stagedAndVerified: true, reviewedReferences: review?.TargetReferences);
            }
            finally { File.Delete(preview); }
        }

        // Give the administrator a way back while every service is still available.
        var engine = new Commands(SetupInstallation.Name, TimeSpan.FromMinutes(1));
        var approved = offline ? [] : ReviewRuns(IndexingRuns(engine, null), confirmStop);
        using var machine = requestApproval("update the Native file service");
        machine.Run(new { operation = "native-upgrade-check", controller });
        machine.Run(new { operation = "register-deployment", disk = storage, controller });
        Transaction update;
        using (var startLock = new FileStream(Path.Combine(SetupInstallation.Root, "start.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
        {
            if (SetupRelease.Active != previous || (installerStopped && !MaintenanceStop.Matches(previous.Id)) ||
                File.ReadAllText(SetupInstallation.ProfilePath) != originalProfile ||
                (offline ? SetupInstallation.IsRunning() : SetupInstallation.CurrentStatus().Stage != "ready"))
                throw new InvalidOperationException("The active installation changed during preflight. Refresh Setup and retry.");
            update = Save(new Transaction(Guid.NewGuid(), previous, incoming, "quiescing",
                RestartOnRollback: !offline || installerStopped));
        }

        try
        {
            if (installerStopped) MaintenanceStop.Clear();
            if (!offline) DrainForUpdate(progress, engine, priorInstallation.Plan()["services"]!);
            progress.Report("Stopping the current release…");
            StopRuntime();
            // Only the private review process can admit or change a job here.
            // This also catches requests already inside the API when ingress closed.
            progress.Report("Checking saved indexing runs…");
            priorInstallation.WithStoppedIndexingApi(name => StopApprovedRuns(engine, approved, confirmStop, name));
            progress.Report("Taking a verified recovery copy…");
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
            if (failure is OperationCanceledException) throw;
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
        var hashes = new Dictionary<string, string>();
        var deployment = SetupInstallation.Open((update.Previous ?? update.Target).Payload);
        deployment.WithRecoverySession((commands, image) =>
        {
            Require(Budget(state, storage, 0, 0, 0, volumeBytes: deployment.RecoveryBytes(commands, image)));
            Installation.EnsurePrivateState(Path.GetDirectoryName(snapshot.Profile)!);
            RecoveryFiles.CopyTree(state, snapshot.State, (file, hash) =>
                hashes.Add("state/" + Path.GetRelativePath(snapshot.State, file), hash));
            Installation.EnsurePrivateState(snapshot.Volumes);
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
        if (update.RestartOnRollback)
        {
            SetupInstallation.Start(new(), update.Previous);
            WaitFor("ready", progress);
        }
        FinishUpgrade(update);
        progress.Report(update.RestartOnRollback ? "The previous release is running. You can open the Console or retry the update."
            : "The previous release was restored and is stopped.");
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

    internal sealed record IndexRun(string Key, string Description);

    static IndexRun[] IndexingRuns(Commands engine, string[]? approved, string? container = null)
    {
        string name = container ?? SetupInstallation.Name + "-rokorag";
        var labels = engine.Inspect("container", name)?["Config"]?["Labels"];
        if ((string?)labels?["rokorag.installation"] != SetupInstallation.Name || (string?)labels?["rokorag.service"] != "rokorag")
            throw new InvalidDataException("Could not verify the indexing API container.");
        using var script = new StreamReader(typeof(UpgradeCoordinator).Assembly.GetManifestResourceStream("indexing_maintenance.py")!);
        string result = engine.WslWithInput(JsonSerializer.Serialize(approved), "exec", "-i", name,
            "/usr/local/bin/rokorag-secret-entrypoint", "/app/.venv/bin/python", "-c", script.ReadToEnd());
        return JsonSerializer.Deserialize<IndexRun[]>(result) ?? throw new InvalidDataException("No indexing status received.");
    }

    internal static string[] ReviewRuns(IndexRun[] runs, Func<string, bool>? confirm)
    {
        if (runs.Length != 0 && confirm?.Invoke(string.Join("\n", runs.Select(run => run.Description))) != true)
            throw new OperationCanceledException("Indexing can continue. The upgrade was cancelled.");
        return runs.Select(run => run.Key).ToArray();
    }

    static void StopApprovedRuns(Commands engine, string[] approved, Func<string, bool>? confirm, string name)
    {
        while (IndexingRuns(engine, approved, name) is { Length: > 0 } remaining)
            approved = ReviewRuns(remaining, confirm);
    }

    internal static string[] UnreleasedIndexQueues(string listing) =>
        JsonNode.Parse(listing)!.AsArray().Where(queue =>
        {
            string name = (string)queue!["name"]!;
            return (name == "rokorag.scans" || name.StartsWith("rokorag.files.", StringComparison.Ordinal)) &&
                ((long)queue["messages_unacknowledged"]! > 0 || (long)queue["consumers"]! > 0);
        }).Select(queue => (string)queue!["name"]!).ToArray();

    static void DrainForUpdate(IProgress<string> progress, Commands engine, JsonNode services)
    {
        string owner = SetupInstallation.Name;
        progress.Report("Closing access and pausing scans and indexing…");
        void Stop(string service, int replica = 1)
        {
            string name = owner + "-" + service + (replica == 1 ? "" : $"-{replica}");
            var container = engine.Inspect("container", name);
            if (container == null) return;
            var labels = container["Config"]?["Labels"];
            if ((string?)labels?["rokorag.installation"] != owner || (string?)labels?["rokorag.service"] != service)
                throw new InvalidDataException($"Cannot verify ownership of {name} before maintenance.");
            if ((bool?)container["State"]?["Running"] == true)
            {
                progress.Report($"Stopping {name}…");
                // Match the normal deployment shutdown grace period for releasing a delivery.
                try { engine.Wsl("container", "stop", "--time", "15", name); }
                catch (TimeoutException error) { throw new TimeoutException($"Timed out stopping {name}.", error); }
                if ((bool?)engine.Inspect("container", name)?["State"]?["Running"] == true)
                    throw new IOException($"{name} is still running.");
            }
        }
        foreach (string service in new[] { "mcp-tunnel-manager", "mcp-claude", "mcp-direct", "traefik", "scan-worker" })
            Stop(service);
        int replicas = (int?)services["indexing-worker"]?["deploy"]?["replicas"] ?? 1;
        for (int i = 1; i <= replicas; i++) Stop("indexing-worker", i);
        // Closing consumers requeues unfinished deliveries. Ready work remains durable.
        // Broker disconnect propagation should finish promptly once all worker processes have exited.
        var deadline = DateTime.UtcNow.AddMinutes(1);
        string blocking = "";
        while (DateTime.UtcNow < deadline)
        {
            var result = engine.Wsl("exec", owner + "-rabbitmq", "rabbitmqctl", "-q", "list_queues",
                "--formatter", "json", "name", "messages_unacknowledged", "consumers");
            blocking = string.Join(", ", UnreleasedIndexQueues(result));
            if (blocking.Length == 0)
            {
                Installation.CheckExportIdle(engine, owner, (string)services["console"]!["image"]!);
                return;
            }
            progress.Report($"Waiting for consumers to release {blocking}…");
            Thread.Sleep(TimeSpan.FromSeconds(2));
        }
        throw new TimeoutException($"RabbitMQ still reports active consumers or deliveries on {blocking}. Check queue consumers in Indexing.");
    }

    internal static void WaitFor(string expected, IProgress<string>? progress = null)
    {
        var elapsed = System.Diagnostics.Stopwatch.StartNew();
        MonitorReadiness(expected, SetupInstallation.CurrentStatus, SetupInstallation.IsRunning,
            () => elapsed.Elapsed, Thread.Sleep, progress);
    }

    internal static void MonitorReadiness(string expected, Func<SetupInstallation.Status> read,
        Func<bool> running, Func<TimeSpan> elapsed, Action<int> delay, IProgress<string>? progress)
    {
        // Queued is written before the worker starts. An abandoned launch can leave it behind.
        string? previous = null;
        while (true)
        {
            var status = read();
            if (status.Stage == expected) return;
            if (status.Stage == "queued" && elapsed() >= TimeSpan.FromMinutes(45) && !running())
                throw new InvalidOperationException("The queued RokoRAG background process did not start.");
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
            delay(700);
        }
    }
}
