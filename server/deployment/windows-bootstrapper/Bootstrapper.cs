using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using Microsoft.Win32;
using System.Collections.Generic;
using System.Threading.Tasks;
using System.Threading;
using System.Windows.Forms;
using RokoRAG.Setup;
using WixToolset.BootstrapperApplicationApi;

namespace RokoRAG.Bootstrap;

internal sealed class Bootstrapper : BootstrapperApplication
{
    IBootstrapperCommand command = null!;
    MaintenanceWindow window = null!;
    LaunchAction action;
    bool registered, ownsStop, finished, operationStarted, showingResult;
    bool desktopRuntimeReady, aspNetRuntimeReady, foundRelatedBundle;
    bool explicitUninstall, deletingLocalData;
    bool machineDataRemoved;
    bool planningAfterNativeRecovery;
    bool deleteExports;
    string[] externalExports = Array.Empty<string>();
    string? remainingDeployment;
    readonly HashSet<string> relatedVersions = new(StringComparer.OrdinalIgnoreCase);
    Guid? nativeAfterApply;
    Mutex? nativeMaintenance;
    FileStream? maintenanceLock, startupLock;
    SetupWindowSession? windowSession;
    TaskCompletionSource<bool>? decision;
    int result;
    string? lockFailure;
    string? updateMode;
    string? bundleDiagnostic;

    static int Main(string[] args)
    {
        if (args.Length == 3 && args[0] == "--purge-machine-deployment" &&
            args[1] is ("exports" or "keep") && args[2] is ("review" or "quiet"))
        {
            // Legacy custom disks require the shell folder picker, which needs STA.
            int exitCode = 1603;
            var review = new Thread(() => exitCode = MachineRemoval.Run(args[1] == "exports", args[2] == "review"));
            review.SetApartmentState(ApartmentState.STA);
            review.Start();
            review.Join();
            return exitCode;
        }
        if (args.Length == 2 && args[0] == "--release-setup-windows" && int.TryParse(args[1], out int requester))
        {
            try { return LauncherLocks.ElevatedForce(requester); }
            catch (Exception) { return 5; }
        }
        // Burn connects on the main thread and creates its own STA UI thread.
        ManagedBootstrapperApplication.Run(new Bootstrapper());
        return 0;
    }

    bool Interactive => command.Display == Display.Full;
    bool Related => command.Relation != RelationType.None;

    protected override void OnCreate(CreateEventArgs args)
    {
        base.OnCreate(args);
        command = args.Command;
        action = command.Action;
    }

    protected override void Run()
    {
        Application.EnableVisualStyles();
        // Burn also runs related bundles during upgrades. Only intercept a
        // user's interactive launch, before taking locks or changing HKCU.
        if (Interactive && !Related && !command.Passthrough && command.Resume is (ResumeType.None or ResumeType.Arp) && ElevatedLaunch.IsAdministrator())
        {
            string source = engine.GetVariableString("WixBundleSourceProcessPath");
            string arguments = action switch
            {
                LaunchAction.Repair => "/repair",
                LaunchAction.Uninstall => "/uninstall",
                LaunchAction.Modify => "/modify",
                LaunchAction.Layout => "/layout",
                LaunchAction.Help => "/help",
                _ => ""
            };
            using var recovery = new MaintenanceWindow();
            bool reopened = recovery.RecoverDesktopLaunch(source, arguments);
            engine.Quit(reopened ? 0 : 1602);
            return;
        }
        if (!Related && action == LaunchAction.Install && MaintenanceStop.ActiveRelease() is { } active)
        {
            var manifest = Path.Combine(MaintenanceStop.Root, "releases", active.Id, "payload", "release-manifest.json");
            var data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(manifest));
            if (!data.TryGetValue("imageDelivery", out var delivery) || !Equals(delivery, "registry-v1"))
            {
                const string message = "This installer requires a fresh installation. Open Add or Remove Programs in Windows, " +
                    "select RokoRAG, and choose Uninstall. When the uninstall finishes, run Setup again.";
                engine.Log(LogLevel.Error, message);
                if (Interactive) MessageBox.Show(message, "RokoRAG Setup");
                engine.Quit(1603);
                return;
            }
        }
        // The installed wizard and a resumed install may start outside the shell
        // that launched Burn. Pass only source locations to this installer version.
        if (!Related && action == LaunchAction.Install && command.Resume == ResumeType.None)
        {
            var version = engine.GetVariableVersion("WixBundleVersion");
            using var sources = Registry.CurrentUser.CreateSubKey(@"Software\Context B\RokoRAG\ImageSources\" + version);
            foreach (var variable in new[] { "ROKORAG_IMAGE_REPOSITORY", "ROKORAG_DOCKERHUB_REGISTRY",
                                             "ROKORAG_GHCR_REGISTRY", "ROKORAG_QUAY_REGISTRY" })
                sources.SetValue(variable, Environment.GetEnvironmentVariable(variable) ?? "");
        }
        // The installed wizard may stay open while a standalone uninstall asks for
        // confirmation. Its normal window handoff would swallow that request.
        if (Interactive && !(action == LaunchAction.Uninstall && !Related && !command.Passthrough))
        {
            windowSession = new SetupWindowSession(control: false);
            RecordBundleLaunch(windowSession.OwnsWindow);
            if (!windowSession.OwnsWindow)
            {
                windowSession.ActivateWhenReady(returnToControl: false);
                windowSession.Dispose();
                engine.Quit(0);
                return;
            }
        }
        using (window = new MaintenanceWindow())
        {
            _ = window.Handle;
            if (command.Display is Display.Full or Display.Passive) window.Show();
            windowSession?.Publish(window.Handle);
            window.FormClosing += (_, args) =>
            {
                if (finished) return;
                args.Cancel = true;
                if (decision != null) decision.TrySetResult(false);
                else if (showingResult) window.BeginInvoke(new Action(Quit));
                else if (!operationStarted) window.BeginInvoke(new Action(() => Finish(1602)));
            };
            window.BeginInvoke(new Action(() => engine.Detect(window.Handle)));
            Application.Run();
        }
        windowSession?.Dispose();
        engine.Quit(result);
    }

    protected override void OnDetectBegin(DetectBeginEventArgs args)
    {
        registered = args.RegistrationType == RegistrationType.Full;
        foundRelatedBundle = false;
        relatedVersions.Clear();
    }

    protected override void OnDetectRelatedBundle(DetectRelatedBundleEventArgs args)
    {
        foundRelatedBundle = true;
        if (args.RelationType == RelationType.Upgrade) relatedVersions.Add(args.ProductCode);
    }

    protected override void OnPlanRelatedBundle(PlanRelatedBundleEventArgs args)
    {
        base.OnPlanRelatedBundle(args);
        if (explicitUninstall && relatedVersions.Contains(args.BundleCode)) args.State = RequestState.Absent;
    }

    protected override void OnDetectPackageComplete(DetectPackageCompleteEventArgs args)
    {
        bool present = args.State is PackageState.Present or PackageState.Superseded;
        if (args.PackageId == "Desktop") desktopRuntimeReady = present;
        if (args.PackageId == "AspNet") aspNetRuntimeReady = present;
    }

    protected override void OnDetectComplete(DetectCompleteEventArgs args) => Post(() =>
    {
        if (args.Status < 0) { Finish(args.Status, "Windows could not check the installed RokoRAG packages."); return; }
        if (planningAfterNativeRecovery)
        {
            // The previous detection may still report the removed MSI present.
            // Keep the maintenance mutex through this fresh detect and plan.
            Begin(LaunchAction.Install);
            return;
        }
        if (action == LaunchAction.Help)
        {
            Finish(0, "Run RokoRAG Setup to install. Use /repair or /uninstall for maintenance, and /quiet to run without prompts.");
            return;
        }
        if (Interactive && !Related && !command.Passthrough && command.Resume is (ResumeType.None or ResumeType.Arp) &&
            action is (LaunchAction.Install or LaunchAction.Modify) && MachineRemoval.Owner is string owner &&
            (MaintenanceStop.Removing || owner != System.Security.Principal.WindowsIdentity.GetCurrent().User?.Value))
        {
            window.SetWizardActions(MaintenanceStop.Removing ? "A previous uninstall needs to finish." :
                "Another Windows account owns this deployment. An administrator can uninstall it from this PC.",
                ("Close", () => Finish(0)), ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
            return;
        }
        if (Interactive && !Related && !registered && action == LaunchAction.Install && (relatedVersions.Count != 0 || HasDeploymentFiles() || MachineInstallation.HasApplication()))
        {
            window.SetWizardActions("An existing RokoRAG installation was found.", ("Close", () => Finish(0)),
                ("Continue setup", () => { if (File.Exists(Path.Combine(MaintenanceStop.Root, "ready"))) ShowUpdateModes(); else Begin(LaunchAction.Install); }),
                ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
            return;
        }
        if (!foundRelatedBundle && CanOfferNativeRecovery(Interactive, registered, command.Relation, command.Resume, command.Passthrough, action) &&
            !HasSetupToResume() && NativeCleanup.RemnantsPresent())
        {
            window.SetWizardActions("Native components remain on this PC. Install RokoRAG will request Windows administrator approval to remove unused components before installing. Native components used by another installation are kept.",
                ("Close", () => Finish(0)), ("Remove remaining Native components", RemoveOrphanNative),
                ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)),
                ("Install RokoRAG", () =>
                {
                    if (File.Exists(Path.Combine(MaintenanceStop.Root, "ready"))) ShowUpdateModes();
                    else Begin(LaunchAction.Install);
                }));
            return;
        }
        if (Interactive && !Related && registered && action is LaunchAction.Install or LaunchAction.Modify)
        {
            if (!desktopRuntimeReady || !aspNetRuntimeReady)
            {
                window.SetWizardActions("Setup needs to install or update the Microsoft .NET runtimes before opening the wizard.",
                    ("Cancel", () => Finish(1602)), ("Install prerequisites", () => Begin(LaunchAction.Install)),
                    ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
                return;
            }
            window.SetWizardActions("Choose how to maintain RokoRAG.", ("Cancel", () => Finish(1602)),
                (File.Exists(Path.Combine(MaintenanceStop.Root, "ready")) ? "Change settings" : "Resume setup",
                    () => { try { LaunchWizard(handoff: false); Finish(0); } catch (Exception error) { Finish(1603, error.Message); } }),
                ("Repair", () => Begin(LaunchAction.Repair)), ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
            window.ShowConsoleLink();
            return;
        }
        if (Interactive && !Related && action == LaunchAction.Install && File.Exists(Path.Combine(MaintenanceStop.Root, "ready")))
        {
            ShowUpdateModes();
            return;
        }
        if (Interactive && !Related && action == LaunchAction.Install && !MaintenanceStop.Running())
        {
            window.SetWizardActions("Install RokoRAG on this PC.", ("Cancel", () => Finish(1602)),
                ("Install", () => Begin(LaunchAction.Install)),
                ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
            return;
        }
        Begin(action);
    });

    void ShowUpdateModes()
    {
        operationStarted = false;
        updateMode = null;
        window.SetWizardActions("Quick Setup uses your saved settings. Advanced Setup lets you change memory, processors, and GPU assignments.",
            ("Exit", () => Finish(1602)), ("Quick Setup", () => SelectMode("quick")), ("Advanced Setup", () => SelectMode("advanced")),
            ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
        window.ShowConsoleLink();
    }

    void SelectMode(string mode)
    {
        updateMode = mode;
        Begin(LaunchAction.Install);
    }

    internal static bool CanOfferNativeRecovery(bool interactive, bool registered, RelationType relation, ResumeType resume,
        bool passthrough, LaunchAction action) => interactive && !registered && relation == RelationType.None &&
        !passthrough && resume is (ResumeType.None or ResumeType.Arp) && action is (LaunchAction.Install or LaunchAction.Modify);

    internal static bool CanRecoverBeforeInstall(bool relatedBundle, bool hasSetupToResume, bool registered,
        RelationType relation, ResumeType resume, bool passthrough, LaunchAction original, LaunchAction requested) =>
        requested == LaunchAction.Install && !relatedBundle && !hasSetupToResume &&
        CanOfferNativeRecovery(true, registered, relation, resume, passthrough, original);

    static bool HasSetupToResume() => File.Exists(MaintenanceStop.Launcher) || MaintenanceStop.Running() || MaintenanceStop.Pending ||
        new[] { "ready", "deployment.json", "resume.json", "active-release.json", "update.json", "settings-rollback.json" }
            .Any(name => File.Exists(Path.Combine(MaintenanceStop.Root, name)));

    async void RemoveOrphanNative()
    {
        operationStarted = true;
        try
        {
            nativeMaintenance = NativeCleanup.Acquire();
            window.SetStatus("Checking Native installations on this PC…", working: true);
            bool machineDeployment = MachineRemoval.Owner != null;
            var result = await Task.Run(() => NativeCleanup.Run(NativeCleanup.OrphanController(), Interactive, explicitUninstall));
            if (result.Code == 0 && !machineDeployment && !machineDataRemoved) FinishUserCleanup();
            Finish(result.Code, result.Message, retryNative: result.Code is not (0 or 3010));
        }
        catch (Exception error) { Finish(1603, error.Message, retryNative: true); }
    }

    // Burn can request Uninstall while replacing or rolling back an older
    // bundle. Only a fresh standalone request can authorize deployment cleanup.
    internal static bool CanClean(bool registered, RelationType relation, ResumeType resume,
        LaunchAction original, LaunchAction requested, bool selectedUninstall, bool passthrough) =>
        registered && !passthrough && relation == RelationType.None && resume is (ResumeType.None or ResumeType.Arp) &&
        requested == LaunchAction.Uninstall && (original == LaunchAction.Uninstall ||
            (selectedUninstall && original is (LaunchAction.Install or LaunchAction.Modify)));

    async void Begin(LaunchAction requested, bool selectedUninstall = false)
    {
        explicitUninstall = requested == LaunchAction.Uninstall && CanClean(registered || relatedVersions.Count != 0 || MachineRemoval.Owner != null || HasDeploymentFiles() || MachineInstallation.HasApplication() || NativeCleanup.RemnantsPresent(),
            command.Relation, command.Resume, command.Action, requested, selectedUninstall, command.Passthrough);
        nativeAfterApply = null;
        if (requested == LaunchAction.Uninstall)
            engine.Log(LogLevel.Standard, $"Deployment cleanup authorized: {explicitUninstall}. Bundle relation: {command.Relation}, resume: {command.Resume}.");
        const string warning = "Uninstall RokoRAG? This permanently deletes the installation, its accounts, index, containers and recovery disks, and the machine-wide Native service and its keys. Original documents are kept.";
        // Keep the originating page and its actions intact if the user cancels.
        if (selectedUninstall && Interactive)
        {
            if (!explicitUninstall)
            {
                MessageBox.Show(window, "There is no RokoRAG installation to remove.", "RokoRAG Setup");
                return;
            }
            if (MessageBox.Show(window, warning, "Uninstall RokoRAG", MessageBoxButtons.OKCancel,
                MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.OK)
            {
                explicitUninstall = false;
                return;
            }
        }
        action = requested;
        showingResult = false;
        operationStarted = true;
        engine.Log(LogLevel.Standard, $"RokoRAG maintenance preflight: {action}, UI mode {command.Display}.");
        window.SetStatus("Preparing RokoRAG Setup…", working: true);
        try
        {
            // Burn invokes the preceding bundle as a related uninstall during
            // an upgrade. Its parent already owns all maintenance decisions.
            if (explicitUninstall && !selectedUninstall && Interactive && !await Confirm(warning, "Uninstall RokoRAG"))
            { Finish(1602); return; }
            if (!Related && action is LaunchAction.Install or LaunchAction.Uninstall or LaunchAction.Repair)
            {
                if (!command.Passthrough) nativeMaintenance ??= NativeCleanup.Acquire();
                using (var account = System.Security.Principal.WindowsIdentity.GetCurrent())
                {
                    if (action == LaunchAction.Repair && MaintenanceStop.Removing)
                        throw new IOException("Finish the pending RokoRAG uninstall before repairing.");
                    if (action == LaunchAction.Repair && MaintenanceStop.DeploymentSid is string owner &&
                        owner != account.User!.Value)
                        throw new IOException($"The deployment belongs to {owner}. Use the owning account for repair or choose Uninstall to remove it with administrator approval.");
                    engine.SetVariableString("RokoInstallSid", account.User!.Value, false);
                }
                if (action == LaunchAction.Install)
                {
                    MachineInstallation.CheckAccount();
                    WindowsHost.Check();
                    var destinations = new[]
                    {
                        (Environment.SpecialFolder.ProgramFiles, "RokoAppBytes"),
                        (Environment.SpecialFolder.ProgramFiles, "RokoMachineBytes"),
                        (Environment.SpecialFolder.CommonApplicationData, "RokoCacheBytes")
                    };
                    var volumes = destinations.GroupBy(d => Path.GetPathRoot(Environment.GetFolderPath(d.Item1)), StringComparer.OrdinalIgnoreCase)
                        .ToDictionary(v => v.Key, v => v.Sum(d => engine.GetVariableNumeric(d.Item2)), StringComparer.OrdinalIgnoreCase);
                    bool fresh = !File.Exists(Path.Combine(MaintenanceStop.Root, "ready"));
                    if (fresh)
                    {
                        // The verified release and archive are staged on the profile drive.
                        var stageDrive = Path.GetPathRoot(MaintenanceStop.Root);
                        volumes.TryGetValue(stageDrive, out long reserved);
                        volumes[stageDrive] = reserved + engine.GetVariableNumeric("RokoAppBytes") + engine.GetVariableNumeric("RokoArchiveBytes");
                    }
                    foreach (var volume in volumes) WindowsDisk.Require(volume.Key, volume.Value);
                    if (fresh)
                    {
                        long data = engine.GetVariableNumeric("RokoDataBytes");
                        long Required(DriveInfo drive) => Math.Max(WindowsDisk.MinimumFree,
                            data + (volumes.TryGetValue(drive.Name, out long files) ? files : 0));
                        var drives = DriveInfo.GetDrives().Where(d => d.DriveType == DriveType.Fixed && d.IsReady).ToArray();
                        if (!drives.Any(d => d.AvailableFreeSpace >= Required(d)))
                            throw new IOException("Free space or attach a local data drive. " + string.Join(" ", drives.Select(d =>
                                $"{d.Name} has {d.AvailableFreeSpace / 1e9:N2} GB free and needs {Required(d) / 1e9:N2} GB.")));
                    }
                    if (!planningAfterNativeRecovery && CanRecoverBeforeInstall(foundRelatedBundle, HasSetupToResume(), registered,
                        command.Relation, command.Resume, command.Passthrough, command.Action, requested) && NativeCleanup.RemnantsPresent())
                    {
                        while (true)
                        {
                            window.SetStatus("Checking Native ownership and removing unused components before installation. Windows may request administrator approval.", working: true);
                            window.Update();
                            var cleanup = await Task.Run(() => NativeCleanup.Run(NativeCleanup.OrphanController(), Interactive));
                            engine.Log(LogLevel.Standard, cleanup.Message);
                            if (cleanup.Code == 0) break;
                            if (cleanup.Code == 3010 || !Interactive || !await Confirm(cleanup.Message, "Retry"))
                            { Finish(cleanup.Code, cleanup.Message); return; }
                        }
                        planningAfterNativeRecovery = true;
                        window.SetStatus("Checking Windows packages before installing RokoRAG…", working: true);
                        engine.Detect(window.Handle);
                        return;
                    }
                    planningAfterNativeRecovery = false;
                }
                if (!explicitUninstall || MachineRemoval.Owner == null)
                {
                    if (explicitUninstall)
                    {
                        DeploymentPurge.Check(Path.Combine(MaintenanceStop.Root, "update.lock"));
                        DeploymentPurge.Check(Path.Combine(MaintenanceStop.Root, "start.lock"));
                        if (HasDeploymentFiles()) Directory.CreateDirectory(MaintenanceStop.Root);
                    }
                    if (Directory.Exists(MaintenanceStop.Root))
                    {
                        maintenanceLock = MaintenanceStop.UpdateLock();
                        startupLock = MaintenanceStop.StartLock();
                        if (!explicitUninstall && (File.Exists(Path.Combine(MaintenanceStop.Root, "update.json")) ||
                            File.Exists(Path.Combine(MaintenanceStop.Root, "settings-rollback.json"))))
                            throw new InvalidOperationException("Open RokoRAG Setup to resume an update, or Control to recover settings, before continuing.");
                        ownsStop = MaintenanceStop.Pending;
                    }
                    if (updateMode != null)
                    {
                        var programs = new List<string>();
                        foreach (var process in LauncherLocks.Find(MaintenanceStop.Launcher))
                            programs.Add($"RokoRAG Setup or Control (PID {process.Pid})");
                        if (programs.Count != 0)
                        {
                            bool back = false;
                            var choice = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                            decision = choice;
                            window.SetWizardActions("Before we can apply the updates, you need to close the following programs.\n\n" +
                                string.Join("\n", programs),
                                ("Cancel", () => choice.TrySetResult(false)),
                                ("Back", () => { back = true; choice.TrySetResult(false); }),
                                ("Close windows and continue", () => choice.TrySetResult(true)));
                            var stop = await choice.Task;
                            decision = null;
                            if (back) { ReleaseMaintenanceLock(); ShowUpdateModes(); return; }
                            if (!stop) { Finish(1602); return; }
                        }
                    }
                    // Coordinated releases run from their protected release directory.
                    // Keep serving until the incoming wizard has verified disks and images.
                    bool coordinatedInstall = action == LaunchAction.Install && MaintenanceStop.ActiveRelease() != null;
                    if (!coordinatedInstall && (MaintenanceStop.Running() || explicitUninstall && HasDeploymentFiles()))
                    {
                        if (Interactive && !explicitUninstall && updateMode == null && !await Confirm("RokoRAG is currently running. Stop now?\n\nThe Console and search will be unavailable during maintenance.", "Stop now"))
                        { Finish(1602); return; }
                        engine.Log(LogLevel.Standard, Interactive ? "User confirmed the RokoRAG shutdown." : "Stopping RokoRAG for unattended maintenance.");
                        if (!ownsStop && !explicitUninstall)
                        {
                            var active = MaintenanceStop.ActiveRelease() ?? throw new InvalidOperationException("Setup could not identify the running RokoRAG release.");
                            MaintenanceStop.Record(active.Id);
                            ownsStop = true;
                        }
                        window.SetStatus("Stopping RokoRAG…", working: true);
                        await Task.Run(() => MaintenanceStop.Stop(explicitUninstall));
                    }
                }
                window.SetStatus("Closing RokoRAG Setup and Control…", working: true);
                if ((await Task.Run(() => LauncherLocks.CloseNormally(MaintenanceStop.Launcher))).Length != 0)
                {
                    if (Interactive && !await Confirm("Some RokoRAG windows are still open. Force quit?\n\nUnsaved choices in those windows will be lost.", "Force quit"))
                    { Finish(1602); return; }
                    if (!await ReleaseLauncher()) { Finish(1602); return; }
                }
            }
            if (explicitUninstall)
            {
                var controller = MachineRemoval.Owner == null ? NativeCleanup.OrphanController() : Guid.Empty;
                if (controller != Guid.Empty) NativeCleanup.RecordController(controller);
                if (Interactive)
                    deleteExports = MessageBox.Show(window, "Also delete exported backups? Choosing Yes removes exports in the RokoRAG backup folder and lets you select backup files saved elsewhere.", "Exported backups",
                        MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
                if (deleteExports)
                {
                    using var picker = new OpenFileDialog { Multiselect = true, Filter = "RokoRAG backups (*.tar.age)|*.tar.age",
                        Title = "Select external backups to delete, or cancel to keep external files" };
                    if (picker.ShowDialog(window) == DialogResult.OK) externalExports = picker.FileNames;
                }
                if (MachineRemoval.Owner != null)
                {
                    int result = await Task.Run(() => MachineRemoval.Launch(deleteExports, Interactive));
                    if (result != 0) { Finish(result, "Deployment removal did not complete. Resolve the reported issue and retry uninstall."); return; }
                    machineDataRemoved = true;
                    foreach (string path in externalExports) DeploymentPurge.RemoveSelectedExport(path);
                    controller = Guid.TryParse(Registry.GetValue(@"HKEY_LOCAL_MACHINE\" + MachineRemoval.Record, "Controller", null) as string,
                        out var registeredController) ? registeredController : Guid.Empty;
                }
                else await CleanDeployment();
                if (remainingDeployment != null) throw new IOException(remainingDeployment);
                nativeAfterApply = controller;
            }
            window.SetStatus(action == LaunchAction.Uninstall ? "Removing the RokoRAG launcher…" : "Preparing Windows components…", working: true);
            engine.Plan(action);
        }
        catch (Exception error) { Finish(1603, error.Message); }
    }

    async Task<bool> ReleaseLauncher()
    {
        window.SetStatus("Closing the remaining RokoRAG windows…", working: true);
        if (await Task.Run(() =>
        {
            LauncherLocks.Force(MaintenanceStop.Launcher);
            return LauncherLocks.Find(MaintenanceStop.Launcher).Length == 0;
        })) return true;
        while (Interactive)
        {
            const string approval = "Windows will ask for administrator approval to close a RokoRAG window in another Windows session.";
            if (!window.IsActive && !await Confirm(approval, "Continue")) return false;
            window.SetStatus(approval, working: true);
            window.Update();
            try { if (await Task.Run(ReleaseElevated)) return true; }
            catch (Win32Exception error) when (error.NativeErrorCode == 1223)
            {
                if (!await Confirm("Windows did not grant approval to close the RokoRAG window.", "Retry")) return false;
                continue;
            }
            break;
        }
        throw new IOException("Setup could not close a process using the RokoRAG launcher. Retry with permission to close that process.");
    }

    static bool ReleaseElevated()
    {
        using var caller = Process.GetCurrentProcess();
        using var helper = Process.Start(new ProcessStartInfo(Application.ExecutablePath, $"--release-setup-windows {caller.Id}")
        { UseShellExecute = true, Verb = "runas" });
        return helper != null && helper.WaitForExit(30000) && helper.ExitCode == 0 && LauncherLocks.Find(MaintenanceStop.Launcher).Length == 0;
    }

    async Task<bool> Confirm(string message, string accept, string decline = "Cancel")
    {
        var choice = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        decision = choice;
        window.SetWizardActions(message, (decline, () => choice.TrySetResult(false)), (accept, () => choice.TrySetResult(true)));
        window.ActiveControl = (Control?)window.CancelButton;
        SetupAttention.Request(window.Handle);
        try { return await choice.Task; }
        finally { decision = null; window.CancelButton = null; }
    }

    protected override void OnPlanComplete(PlanCompleteEventArgs args) => Post(async () =>
    {
        if (args.Status < 0) { Finish(args.Status, "Windows could not plan the RokoRAG package changes."); return; }
        const string approval = "Setup is ready to apply Windows package changes. Windows may ask for administrator approval to install shared components.";
        try
        {
            if (!explicitUninstall && Interactive && !window.IsActive && !await Confirm(approval, "Apply changes")) { Finish(1602); return; }
            window.SetStatus(approval, working: true);
            window.Update();
            engine.Apply(window.Handle);
        }
        catch (Exception error) { Finish(1603, error.Message); }
    });

    protected override void OnProgress(ProgressEventArgs args) => Post(() => window.ShowProgress(args.OverallPercentage));

    static bool HasDeploymentFiles() =>
        Directory.Exists(MaintenanceStop.Root) ||
        Directory.Exists(Path.Combine(MaintenanceStop.Vendor, "deployments", "rokorag")) ||
        File.Exists(Path.Combine(MaintenanceStop.Vendor, "wsl", "rokorag", "storage.vhdx")) ||
        File.Exists(Path.Combine(MaintenanceStop.Vendor, "wsl", "rokorag", "swap.vhdx"));

    async Task CleanDeployment()
    {
        while (true)
        {
            try
            {
                deletingLocalData = true;
                window.SetStatus("Removing RokoRAG disks and installation files…", working: true);
                await Task.Run(() =>
                {
                    var errors = new List<string>();
                    void TryRemove(Action remove)
                    {
                        try { remove(); }
                        catch (Exception error) { errors.Add(error.Message); }
                    }
                    TryRemove(() => DeploymentPurge.Files(MaintenanceStop.Vendor, deleteExports));
                    foreach (string export in externalExports) TryRemove(() => DeploymentPurge.RemoveSelectedExport(export));
                    TryRemove(DeploymentPurge.RemoveUserIntegration);
                    if (errors.Count != 0) throw new IOException(string.Join(Environment.NewLine, errors));
                });
                if (ownsStop) { MaintenanceStop.Clear(); ownsStop = false; }
                remainingDeployment = null;
                return;
            }
            catch (Exception error)
            {
                engine.Log(LogLevel.Error, error.Message);
                remainingDeployment = error.Message;
                    if (!Interactive || !await Confirm(error.Message + "\nRetry these files now?", "Retry", "Cancel removal")) return;
            }
        }
    }

    protected override void OnExecuteFilesInUse(ExecuteFilesInUseEventArgs args)
    {
        lockFailure = "A process opened a package file during setup. Close the process or retry with permission to release the file. Details: " + string.Join(", ", args.Files);
        engine.Log(LogLevel.Error, lockFailure);
        args.Result = Result.Cancel;
    }

    protected override void OnApplyComplete(ApplyCompleteEventArgs args) => Post(async () =>
    {
        if (args.Status < 0) { Finish(args.Status, lockFailure ?? "Windows could not complete RokoRAG Setup. See the installer log for details."); return; }
        try
        {
            if (action == LaunchAction.Uninstall && ownsStop)
            {
                MaintenanceStop.Clear();
                ownsStop = false;
            }
            if (action == LaunchAction.Uninstall && nativeAfterApply is Guid controller)
            {
                nativeAfterApply = null;
                window.SetStatus("Checking whether this PC still needs Native…", working: true);
                bool pendingReboot = await Task.Run(MachineInstallation.RemoveRemainingApplication);
                var cleanup = await Task.Run(() => NativeCleanup.Run(controller, Interactive, purge: true));
                if (cleanup.Code == 0 && !machineDataRemoved) FinishUserCleanup();
                if (remainingDeployment != null)
                {
                    Finish(1603, "Uninstall incomplete. Run this setup bundle again after resolving these items.\n" + remainingDeployment + "\n" + cleanup.Message);
                    return;
                }
                if (cleanup.Code == 0 && (pendingReboot || args.Restart != ApplyRestart.None))
                    Finish(3010, cleanup.Message + " Restart Windows to finish uninstalling RokoRAG.");
                else Finish(cleanup.Code, cleanup.Message, retryNative: cleanup.Code is not (0 or 3010));
                return;
            }
            if (args.Restart != ApplyRestart.None)
            {
                Finish(3010, "Restart Windows to finish installing the required components.");
                return;
            }
            if (!Related && action == LaunchAction.Install)
                await Task.Run(MachineInstallation.RetireLegacyLauncher);
            if (Interactive && !Related && action is LaunchAction.Install or LaunchAction.Repair)
            {
                bool handoff = ownsStop && action == LaunchAction.Install;
                if (!handoff) Restore();
                ReleaseMaintenanceLock();
                LaunchWizard(handoff);
                ownsStop = false;
            }
            Finish(0);
        }
        catch (Exception error) { Finish(1603, error.Message); }
    });

    void RecordBundleLaunch(bool ownsWindow)
    {
        if (Related) return;
        try
        {
            string? path = engine.ContainsVariable("WixBundleOriginalSource") ? engine.GetVariableString("WixBundleOriginalSource") : null;
            string? hash = null;
            try
            {
                if (path != null && File.Exists(path))
                {
                    using var file = File.OpenRead(path);
                    using var sha = SHA256.Create();
                    hash = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "");
                }
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException)
            { engine.Log(LogLevel.Standard, "Could not fingerprint the original bundle source: " + error.Message); }
            bundleDiagnostic = new JavaScriptSerializer().Serialize(new {
                LaunchUtc = DateTime.UtcNow.ToString("O"), OriginalSource = path, OriginalSourceSha256 = hash,
                BundleVersion = engine.GetVariableVersion("WixBundleVersion"),
                ProviderKey = engine.GetVariableString("WixBundleProviderKey"),
                PackagedSetupDllSha256 = engine.GetVariableString("RokoSetupDllSha256"),
                ActivatedExistingWindow = !ownsWindow
            });
            // A second bundle may only activate an existing wizard. Keep that launch
            // distinct from the bundle which actually created the wizard process.
            using var key = Registry.CurrentUser.CreateSubKey(@"Software\Context B\RokoRAG\Diagnostics");
            key.SetValue("LastBundleLaunch", bundleDiagnostic);
        }
        catch (Exception error) { engine.Log(LogLevel.Standard, "Bundle diagnostics unavailable: " + error.Message); }
    }

    void LaunchWizard(bool handoff)
    {
        var bounds = window.WindowState == FormWindowState.Minimized ? window.RestoreBounds : window.Bounds;
        string arguments = handoff ? "--installer-maintenance" : "--from-bootstrapper";
        if (updateMode != null) arguments += " --review-" + updateMode;
        if (window.ReturnToControl) arguments += " --from-control";
        var launch = new ProcessStartInfo(MaintenanceStop.Launcher, arguments) { UseShellExecute = false };
        launch.EnvironmentVariables["ROKORAG_SETUP_BUNDLE_DIAGNOSTIC"] = bundleDiagnostic;
        launch.EnvironmentVariables[SetupWindowPlacement.Variable] = SetupWindowPlacement.Encode(bounds.X, bounds.Y, bounds.Width, bounds.Height);
        window.Hide();
        windowSession?.Dispose();
        windowSession = null;
        try
        {
            using var setup = Process.Start(launch);
            if (setup == null) throw new IOException("Windows could not open RokoRAG Setup.");
            window.ReturnToControl = false;
        }
        catch
        {
            windowSession = new SetupWindowSession(control: false);
            if (windowSession.OwnsWindow) windowSession.Publish(window.Handle);
            window.Show();
            throw;
        }
    }

    void Restore()
    {
        ReleaseStartupLock();
        if (!ownsStop || deletingLocalData) return;
        MaintenanceStop.Restore();
        ownsStop = false;
    }

    void ReleaseStartupLock() { startupLock?.Dispose(); startupLock = null; }

    void FinishUserCleanup()
    {
        // Retain the machine-wide maintenance mutex until the last user paths
        // are retired. Windows cannot delete our exclusively opened lock files.
        ReleaseStartupLock();
        maintenanceLock?.Dispose();
        maintenanceLock = null;
        foreach (string name in new[] { "start.lock", "update.lock" })
        {
            string path = Path.Combine(MaintenanceStop.Root, name);
            if (File.Exists(path))
            {
                using var lease = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.Delete);
                if (lease.Length != 0) throw new IOException($"Unexpected contents in {path}.");
                File.Delete(path);
            }
        }
        foreach (string path in new[] { MaintenanceStop.Root, Path.Combine(MaintenanceStop.Vendor, "Programs"), MaintenanceStop.Vendor })
            if (Directory.Exists(path) && !Directory.EnumerateFileSystemEntries(path).Any()) Directory.Delete(path);
        const string product = @"Software\Context B\RokoRAG";
        using (var diagnostics = Registry.CurrentUser.OpenSubKey(product + @"\Diagnostics", true))
            diagnostics?.DeleteValue("LastBundleLaunch", false);
        using (var media = Registry.CurrentUser.OpenSubKey(product + @"\ImageMedia", true))
            if (media != null)
                foreach (string name in media.GetValueNames().Where(n => Version.TryParse(n, out _))) media.DeleteValue(name);
        using (var sources = Registry.CurrentUser.OpenSubKey(product + @"\ImageSources", true))
            if (sources != null)
                foreach (string version in sources.GetSubKeyNames().Where(v => Version.TryParse(v, out _)))
                    sources.DeleteSubKey(version, false);
        foreach (string path in new[] { product + @"\Diagnostics", product + @"\ImageMedia", product + @"\ImageSources", product, @"Software\Context B" })
        {
            using var key = Registry.CurrentUser.OpenSubKey(path);
            if (key != null && key.SubKeyCount == 0 && key.ValueCount == 0) Registry.CurrentUser.DeleteSubKey(path, false);
        }
    }

    void ReleaseMaintenanceLock()
    {
        ReleaseStartupLock();
        maintenanceLock?.Dispose();
        maintenanceLock = null;
        nativeMaintenance?.ReleaseMutex();
        nativeMaintenance?.Dispose();
        nativeMaintenance = null;
    }

    void Finish(int code, string? message = null, bool retryNative = false)
    {
        try { Restore(); }
        catch (Exception error)
        {
            if (code is 0 or 1602) code = 1603;
            message = string.Join(Environment.NewLine, new[] { message, error.Message });
        }
        finally { ReleaseMaintenanceLock(); }
        // Preserve Windows Installer return codes (including cancellation and reboot).
        result = (code & unchecked((int)0xFFFF0000)) == unchecked((int)0x80070000) ? code & 0xFFFF : code;
        if (message != null)
        {
            engine.Log(code is 0 or 3010 ? LogLevel.Standard : LogLevel.Error, message);
            if (Interactive)
            {
                showingResult = true;
                if (retryNative)
                {
                    window.SetWizardActions(message, ("Close", Quit), ("Retry", () =>
                    {
                        showingResult = false;
                        RemoveOrphanNative();
                    }));
                }
                else if (result is 1223 or 1602)
                {
                    window.SetWizardActions(message, ("Cancel", Quit), ("Retry", () =>
                    {
                        showingResult = operationStarted = false;
                        lockFailure = null;
                        window.SetStatus("Checking this PC…", working: true);
                        engine.Detect(window.Handle);
                    }));
                    window.ActiveControl = (Control?)window.CancelButton;
                }
                else
                {
                    if (!Related && command.Action is (LaunchAction.Install or LaunchAction.Modify))
                        window.SetWizardActions(message, ("Close", Quit),
                            ("Uninstall", () => Begin(LaunchAction.Uninstall, selectedUninstall: true)));
                    else window.SetWizardActions(message, ("Close", Quit));
                }
                SetupAttention.Request(window.Handle);
                return;
            }
        }
        Quit();
    }

    void Quit()
    {
        if (window.ReturnToControl && File.Exists(MaintenanceStop.Launcher))
        {
            window.Hide();
            windowSession?.Dispose();
            windowSession = null;
            try { using var control = Process.Start(new ProcessStartInfo(MaintenanceStop.Launcher, "--control") { UseShellExecute = false }); }
            catch (Win32Exception error) { engine.Log(LogLevel.Error, error.Message); }
        }
        finished = true;
        Application.ExitThread();
    }

    void Post(Action action) => window.BeginInvoke(action);
}

internal sealed class MaintenanceWindow : Form
{
    readonly LinkLabel console = new() { AutoSize = true, TabStop = true, Visible = false };
    readonly Label status = new() { AutoSize = true, Dock = DockStyle.Top, Margin = new Padding(0, 12, 0, 16) };
    readonly ProgressBar progress = new() { Dock = DockStyle.Top, Height = 10, Visible = false };
    internal readonly FlowLayoutPanel Actions = new() { AutoSize = true, WrapContents = false, Anchor = AnchorStyles.Right };
    readonly FlowLayoutPanel leftActions = new() { AutoSize = true, WrapContents = false, Anchor = AnchorStyles.Left };
    internal bool IsActive => ActiveForm == this;
    internal bool ReturnToControl { get; set; }

    internal MaintenanceWindow()
    {
        Text = "RokoRAG Setup";
        Font = new Font("Segoe UI", 9);
        BackColor = SystemColors.Window;
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        StartPosition = FormStartPosition.Manual;
        var display = Screen.FromPoint(Cursor.Position).WorkingArea;
        // Give the hidden handle the intended monitor before measuring its DPI.
        Bounds = new Rectangle(display.Left, display.Top, Math.Min(800, display.Width), Math.Min(600, display.Height));

        var layout = new TableLayoutPanel { Padding = new Padding(24), Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        var body = new Panel { Dock = DockStyle.Fill, AutoScroll = true, Margin = new Padding(0) };
        var content = new TableLayoutPanel { AutoSize = true, Dock = DockStyle.Top, ColumnCount = 1, RowCount = 4, Margin = new Padding(0) };
        content.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        var heading = new Label { Text = "RokoRAG setup", AutoSize = true, Dock = DockStyle.Top,
            Font = new Font("Segoe UI Semibold", 19.5f), Margin = new Padding(0) };
        content.Controls.Add(heading, 0, 0);
        content.Controls.Add(status, 0, 1);
        content.Controls.Add(console, 0, 2);
        content.Controls.Add(progress, 0, 3);
        console.LinkClicked += (_, _) =>
        {
            if (console.Tag is Uri uri && ConsoleLink.Open(uri) is string error)
            {
                console.Visible = false;
                status.Text += "\n\n" + error;
            }
        };
        body.Controls.Add(content);
        layout.Controls.Add(body, 0, 0);
        var footer = new TableLayoutPanel { AutoSize = true, Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1 };
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        footer.Controls.Add(leftActions, 0, 0);
        footer.Controls.Add(Actions, 1, 0);
        layout.Controls.Add(footer, 0, 1);
        Controls.Add(layout);
        SetStatus("Checking this PC…", working: true);
    }

    protected override void OnLoad(EventArgs args)
    {
        base.OnLoad(args);
        var area = Screen.FromHandle(Handle).WorkingArea;
        int width = Math.Min(LogicalToDeviceUnits(800), area.Width);
        int height = Math.Min(LogicalToDeviceUnits(600), area.Height);
        MinimumSize = new Size(Math.Min(LogicalToDeviceUnits(550), area.Width), Math.Min(LogicalToDeviceUnits(420), area.Height));
        Bounds = new Rectangle(area.Left + (area.Width - width) / 2, area.Top + (area.Height - height) / 2, width, height);
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg != SetupWindowSession.ActivateMessage) { base.WndProc(ref message); return; }
        ReturnToControl |= message.WParam != IntPtr.Zero;
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
        if (!IsActive) SetupAttention.Request(Handle);
    }

    internal void SetWizardActions(string message, (string Label, Action Click) left,
        params (string Label, Action Click)[] right)
    {
        SetStatus(message);
        Button AddButton(FlowLayoutPanel panel, (string Label, Action Click) action)
        {
            var button = new Button { Text = action.Label, AutoSize = true,
                MinimumSize = new Size(LogicalToDeviceUnits(91), LogicalToDeviceUnits(28)) };
            button.Click += (_, _) => action.Click();
            panel.Controls.Add(button);
            return button;
        }
        var exit = AddButton(leftActions, left);
        foreach (var action in right) AddButton(Actions, action);
        CancelButton = exit;
        ActiveControl = right.Length == 0 ? exit : Actions.Controls[0];
    }

    internal void SetStatus(string message, bool working = false)
    {
        console.Visible = false;
        CancelButton = null;
        while (leftActions.Controls.Count > 0) leftActions.Controls[0].Dispose();
        status.Text = message;
        while (Actions.Controls.Count > 0) Actions.Controls[0].Dispose();
        progress.Style = ProgressBarStyle.Marquee;
        progress.Visible = working;
    }

    // This modal loop runs before Burn detection starts. It never publishes
    // itself as the Setup window that acknowledges the desktop handoff.
    internal bool RecoverDesktopLaunch(string source, string arguments)
    {
        bool reopened = false;
        using var lifetime = new CancellationTokenSource();
        FormClosed += (_, _) => lifetime.Cancel();
        async void Reopen()
        {
            SetWizardActions("Reopening Setup as your signed-in Windows user…", ("Close", Close));
            using var attempt = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
            // Explorer automation can stall. Bound both the COM call and the
            // wait for the replacement window so Retry always becomes available.
            var deadline = Task.Delay(TimeSpan.FromSeconds(30), attempt.Token);
            try
            {
                var token = attempt.Token;
                var launch = Task.Run(() => ElevatedLaunch.LaunchBundle(source, arguments, token), token);
                if (await Task.WhenAny(launch, deadline) != launch)
                    throw new TimeoutException("Windows did not confirm that Setup opened.");
                string sid = await launch;
                while (!ElevatedLaunch.Ready(sid, control: false))
                {
                    if (deadline.IsCompleted) throw new TimeoutException("Windows did not confirm that Setup opened.");
                    await Task.Delay(200, token);
                }
                token.ThrowIfCancellationRequested();
                reopened = true;
                Close();
            }
            catch (Exception error)
            {
                if (!lifetime.IsCancellationRequested)
                    SetWizardActions($"Setup could not reopen. {error.Message}\n\nOpen the downloaded RokoRAG-Setup.exe from File Explorer as your signed-in Windows user.",
                        ("Close", Close), ("Retry without administrator privileges", Reopen));
            }
            finally { attempt.Cancel(); }
        }

        SetWizardActions("Setup was opened as administrator. Reopen it as your signed-in Windows user to continue. Windows will ask for administrator approval when a step needs it.",
            ("Close", Close), ("Reopen without administrator privileges", Reopen));
        ShowDialog();
        return reopened;
    }

    internal void ShowConsoleLink()
    {
        if (ConsoleLink.ReadyAddress() is not Uri uri) return;
        const string label = "Console  ";
        console.Tag = uri;
        console.Text = label + uri.AbsoluteUri;
        console.LinkArea = new LinkArea(label.Length, uri.AbsoluteUri.Length);
        console.Visible = true;
    }

    internal void ShowProgress(int percentage)
    {
        progress.Style = ProgressBarStyle.Continuous;
        progress.Value = Math.Max(0, Math.Min(100, percentage));
        progress.Visible = true;
    }
}
