using System.IO;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

internal static partial class UpgradeCoordinator
{
    internal static string RestoreBackup(string package, string identity, JsonObject review, IProgress<string> progress,
        Func<string, bool> syncChoice, MachineBroker machine, InstallInputs? clean = null)
    {
        using var operation = MaintenanceStop.UpdateLock();
        var release = SetupRelease.Incoming.Stage();
        if (clean != null && (SetupRelease.Active != null || File.Exists(SetupInstallation.CompletedPath) || !BackupReview.IsReplacement(review)))
            throw new InvalidOperationException("The new installation or its selected backup changed. Review it again.");
        if ((clean == null && SetupRelease.Active != release) || Pending != null || AdvancedConfiguration.Pending || MaintenanceStop.Pending)
            throw new InvalidOperationException("Finish pending maintenance and open the installed release to restore a backup.");
        var installation = SetupInstallation.Open(release.Payload);
        if (clean != null)
        {
            using var startLock = MaintenanceStop.StartLock();
            if (SetupInstallation.IsRunning()) throw new InvalidOperationException("Another deployment is running.");
            SetupInstallation.CheckSessionName();
            installation.PrepareCleanRestore(clean);
            installation.CheckUpgradeImages(progress, offline: true);
        }
        var (_, storage) = Storage();
        CheckSpace(installation.State, storage, 0, checked(4 * (long)review["database_bytes"]!));
        release.Verify();
        Transaction transaction;
        using (MaintenanceStop.StartLock())
        {
            if (clean == null ? SetupRelease.Active != release || SetupInstallation.CurrentStatus().Stage is not ("ready" or "stopped")
                : SetupRelease.Active != null || SetupInstallation.IsRunning() || File.Exists(Path.Combine(installation.State, "runtime.json")))
                throw new InvalidOperationException("The installation changed. Review the backup again.");
            transaction = Save(new(Guid.NewGuid(), clean == null ? release : null, release, "quiescing", BackupRestore: true, RestartOnRollback: SetupInstallation.IsRunning()));
        }
        string summary;
        try
        {
            progress.Report("Stopping services and verifying a rollback copy…");
            StopRuntime();
            TakeSnapshot(transaction, installation.State, storage);
            transaction = Save(transaction with { Phase = "candidate", HasSnapshotInventory = true });
            progress.Report("Restoring the verified PostgreSQL database…");
            installation.RecoverDatabase(package, identity, review, clean != null);
            ReloadNativeRoots(installation, machine);
            SetupInstallation.Start(clean ?? new(), release, maintenance: true);
            WaitFor("candidate-ready", progress);
            var locations = RestoreLocations(transaction, "review", false);
            bool sync = (int)locations["eligible"]! > 0 && syncChoice((string)locations["report"]!);
            var final = RestoreLocations(transaction, "finish", sync);
            summary = (string)final["report"]!;
            if (final["folders"]!.AsArray().Count > 0)
            {
                var name = SetupInstallation.Name;
                var result = new Commands(name).WslWithInput(new JsonObject { ["id"] = transaction.Id.ToString(),
                    ["folders"] = final["folders"]!.DeepClone() }.ToJsonString(), "exec", "-i", name + "-rokorag",
                    "/usr/local/bin/rokorag-secret-entrypoint", "/app/.venv/bin/python", "-m", "app.services.windows_restore_sync");
                var jobs = JsonNode.Parse(result)!;
                summary += $"\nQueued {jobs["queued"]!.AsArray().Count} sync jobs.";
                foreach (var issue in jobs["issues"]!.AsArray()) summary += "\n" + (string?)issue;
            }
            transaction = Save(transaction with { Phase = "committed" });
        }
        catch (Exception error)
        {
            FinishBackupRestore(Save(transaction with { Failure = error.Message }), progress, machine);
            string outcome = clean == null ? "The previous installation was recovered." : "You can retry recovery from Setup.";
            throw new InvalidOperationException($"Restore stopped. {outcome} {error.Message}", error);
        }
        FinishBackupRestore(transaction, progress, machine);
        return summary;
    }

    static JsonObject RestoreLocations(Transaction transaction, string action, bool sync)
    {
        var name = SetupInstallation.Name;
        var commands = new Commands(name);
        var result = commands.WslWithInput(new JsonObject { ["id"] = transaction.Id.ToString(), ["action"] = action,
            ["sync"] = sync }.ToJsonString(), "exec", "-i", name + "-console", "/usr/local/bin/rokorag-secret-entrypoint",
            "/app/.venv/bin/python", "-m", "console.windows_restore_locations");
        return JsonNode.Parse(result)!.AsObject();
    }

    static void ReloadNativeRoots(Installation installation, MachineBroker machine)
    {
        var pairing = JsonNode.Parse(File.ReadAllText(Path.Combine(installation.State, "identity", "identity.json")))!;
        machine.Run(new { operation = "native-reload-roots", controller = Guid.Parse((string)pairing["controller_id"]!) });
    }

    internal static void ResumeBackupRestore(Transaction reviewed, IProgress<string> progress, MachineBroker? machine)
    {
        using var operation = MaintenanceStop.UpdateLock();
        if (!reviewed.BackupRestore || Pending != reviewed)
            throw new InvalidOperationException("The recovery record changed. Reopen Setup.");
        FinishBackupRestore(reviewed, progress, machine);
    }

    static void FinishBackupRestore(Transaction transaction, IProgress<string> progress, MachineBroker? machine)
    {
        if (transaction.Phase == "committed")
        {
            BackupReview.ClearReplacement();
            if (!SetupInstallation.IsRunning()) SetupInstallation.Start(new(), transaction.Target);
            else if (SetupInstallation.CurrentStatus().Stage == "candidate-ready") SetupInstallation.Publish();
        }
        else
        {
            progress.Report("Recovering the previous installation…");
            StopRuntime();
            if (transaction.Phase is "candidate" or "restoring")
            {
                Save(transaction with { Phase = "restoring" });
                string savedProfile = Path.Combine(SetupInstallation.Root, "recovery", transaction.Id.ToString("N"), "deployment.json");
                var profile = DeploymentProfile.Read(savedProfile);
                var installation = new Installation(profile, savedProfile, transaction.Target.Payload, transaction.Target.Payload);
                var storage = Path.Combine(profile.Storage, profile.Name);
                var snapshot = ApplicationSnapshot(transaction, storage);
                VerifySnapshot(transaction, snapshot);
                RecoveryFiles.RestoreTree(snapshot.Storage, storage);
                RecoveryFiles.RestoreTree(snapshot.State, installation.State);
                Installation.Write(SetupInstallation.ProfilePath, File.ReadAllText(snapshot.Profile));
                transaction = Save(transaction with { Phase = "roots" });
            }
            if (transaction.Phase == "roots")
                ReloadNativeRoots(SetupInstallation.Open(transaction.Target.Payload), machine ?? throw new InvalidOperationException("Windows approval is required to reload Native."));
            else if (transaction.Phase is not ("quiescing" or "restored"))
                throw new InvalidDataException("Unrecognized backup recovery phase.");
            Save(transaction with { Phase = "restored" });
            if (transaction.Previous == null)
            {
                Installation.Write(SetupInstallation.StatePath, System.Text.Json.JsonSerializer.Serialize(
                    new SetupInstallation.Status("failed", "Recovery stopped. Reopen Setup and select the backup to retry.")));
                File.Delete(Journal);
                return;
            }
            if (!transaction.RestartOnRollback)
            {
                Installation.Write(SetupInstallation.StatePath, System.Text.Json.JsonSerializer.Serialize(new SetupInstallation.Status("stopped")));
                File.Delete(Journal);
                return;
            }
            SetupInstallation.Start(new(), transaction.Previous);
        }
        WaitFor("ready", progress);
        File.Delete(Journal);
    }
}
