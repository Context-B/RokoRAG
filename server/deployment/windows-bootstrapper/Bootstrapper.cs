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
    bool desktopRuntimeReady, aspNetRuntimeReady;
    FileStream? maintenanceLock, startupLock;
    SetupWindowSession? windowSession;
    TaskCompletionSource<bool>? decision;
    int result;
    string? lockFailure;
    string? updateMode;
    string? bundleDiagnostic;

    static int Main(string[] args)
    {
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
        if (Interactive && !Related && ElevatedLaunch.IsAdministrator())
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
        // The deployment can start from the Start menu after a reboot. Keep
        // the media location per version so another bundle cannot redirect it.
        if (!Related && engine.ContainsVariable("WixBundleOriginalSource"))
        {
            var source = engine.GetVariableString("WixBundleOriginalSource");
            var version = engine.GetVariableVersion("WixBundleVersion");
            var folder = Path.GetDirectoryName(source);
            if (folder != null && File.Exists(source))
            {
                using var media = Registry.CurrentUser.CreateSubKey(@"Software\Context B\RokoRAG\ImageMedia");
                if (media.GetValue(version) == null || File.Exists(Path.Combine(folder, $"RokoRAG-images-{version}.tar")))
                    media.SetValue(version, folder);
            }
        }
        if (Interactive)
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

    protected override void OnDetectBegin(DetectBeginEventArgs args) => registered = args.RegistrationType == RegistrationType.Full;

    protected override void OnDetectPackageComplete(DetectPackageCompleteEventArgs args)
    {
        bool present = args.State is PackageState.Present or PackageState.Superseded;
        if (args.PackageId == "Desktop") desktopRuntimeReady = present;
        if (args.PackageId == "AspNet") aspNetRuntimeReady = present;
    }

    protected override void OnDetectComplete(DetectCompleteEventArgs args) => Post(() =>
    {
        if (args.Status < 0) { Finish(args.Status, "Windows could not check the installed RokoRAG packages."); return; }
        if (action == LaunchAction.Help)
        {
            Finish(0, "Run RokoRAG Setup to install. Use /repair or /uninstall for maintenance, and /quiet to run without prompts.");
            return;
        }
        if (Interactive && !Related && registered && action is LaunchAction.Install or LaunchAction.Modify)
        {
            if (!desktopRuntimeReady || !aspNetRuntimeReady)
            {
                window.SetWizardActions("Setup needs to install or update the Microsoft .NET runtimes before opening the wizard.",
                    ("Cancel", () => Finish(1602)), ("Install prerequisites", () => Begin(LaunchAction.Install)));
                return;
            }
            window.SetWizardActions("Choose how to maintain RokoRAG.", ("Cancel", () => Finish(1602)),
                (File.Exists(Path.Combine(MaintenanceStop.Root, "ready")) ? "Change settings" : "Resume setup",
                    () => { try { LaunchWizard(handoff: false); Finish(0); } catch (Exception error) { Finish(1603, error.Message); } }),
                ("Repair", () => Begin(LaunchAction.Repair)), ("Uninstall", () => Begin(LaunchAction.Uninstall)));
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
            window.SetWizardActions("Install RokoRAG for this Windows account.", ("Cancel", () => Finish(1602)),
                ("Install", () => Begin(LaunchAction.Install)));
            return;
        }
        Begin(action);
    });

    void ShowUpdateModes()
    {
        operationStarted = false;
        updateMode = null;
        window.SetWizardActions("Quick Setup uses your saved settings. Advanced Setup lets you change memory, processors, and GPU assignments.",
            ("Exit", () => Finish(1602)), ("Quick Setup", () => SelectMode("quick")), ("Advanced Setup", () => SelectMode("advanced")));
        window.ShowConsoleLink();
    }

    void SelectMode(string mode)
    {
        updateMode = mode;
        Begin(LaunchAction.Install);
    }

    async void Begin(LaunchAction requested)
    {
        action = requested;
        operationStarted = true;
        engine.Log(LogLevel.Standard, $"RokoRAG maintenance preflight: {action}, UI mode {command.Display}.");
        window.SetStatus("Preparing RokoRAG Setup…", working: true);
        try
        {
            // Burn invokes the preceding bundle as a related uninstall during
            // an upgrade. Its parent already owns all maintenance decisions.
            if (!Related && action is LaunchAction.Install or LaunchAction.Uninstall or LaunchAction.Repair)
            {
                if (action == LaunchAction.Install)
                {
                    WindowsHost.Check();
                    var destinations = new[]
                    {
                        (Environment.SpecialFolder.LocalApplicationData, "RokoAppBytes"),
                        (Environment.SpecialFolder.ProgramFiles, "RokoMachineBytes"),
                        (Environment.SpecialFolder.CommonApplicationData, "RokoCacheBytes")
                    };
                    var volumes = destinations.GroupBy(d => Path.GetPathRoot(Environment.GetFolderPath(d.Item1)), StringComparer.OrdinalIgnoreCase)
                        .ToDictionary(v => v.Key, v => v.Sum(d => engine.GetVariableNumeric(d.Item2)), StringComparer.OrdinalIgnoreCase);
                    bool fresh = !File.Exists(Path.Combine(MaintenanceStop.Root, "ready"));
                    if (fresh)
                    {
                        // Programs and the verified release copy both live in LocalAppData.
                        var stageDrive = Path.GetPathRoot(MaintenanceStop.Root);
                        volumes[stageDrive] += engine.GetVariableNumeric("RokoAppBytes") + engine.GetVariableNumeric("RokoArchiveBytes");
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
                }
                if (Directory.Exists(MaintenanceStop.Root))
                {
                    maintenanceLock = MaintenanceStop.UpdateLock();
                    startupLock = MaintenanceStop.StartLock();
                    if (File.Exists(Path.Combine(MaintenanceStop.Root, "update.json")) ||
                        File.Exists(Path.Combine(MaintenanceStop.Root, "settings-rollback.json")))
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
                if (!coordinatedInstall && MaintenanceStop.Running())
                {
                    if (Interactive && updateMode == null && !await Confirm("RokoRAG is currently running. Stop now?\n\nThe Console and search will be unavailable during maintenance.", "Stop now"))
                    { Finish(1602); return; }
                    engine.Log(LogLevel.Standard, Interactive ? "User confirmed the RokoRAG shutdown." : "Stopping RokoRAG for unattended maintenance.");
                    if (!ownsStop)
                    {
                        var active = MaintenanceStop.ActiveRelease() ?? throw new InvalidOperationException("Setup could not identify the running RokoRAG release.");
                        MaintenanceStop.Record(active.Id);
                        ownsStop = true;
                    }
                    window.SetStatus("Stopping RokoRAG…", working: true);
                    await Task.Run(MaintenanceStop.Stop);
                }

                window.SetStatus("Closing RokoRAG Setup and Control…", working: true);
                if ((await Task.Run(() => LauncherLocks.CloseNormally(MaintenanceStop.Launcher))).Length != 0)
                {
                    if (Interactive && !await Confirm("Some RokoRAG windows are still open. Force quit?\n\nUnsaved choices in those windows will be lost.", "Force quit"))
                    { Finish(1602); return; }
                    if (!await ReleaseLauncher()) { Finish(1602); return; }
                }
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

    async Task<bool> Confirm(string message, string accept)
    {
        var choice = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        decision = choice;
        window.SetWizardActions(message, ("Cancel", () => choice.TrySetResult(false)), (accept, () => choice.TrySetResult(true)));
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
            if (Interactive && !window.IsActive && !await Confirm(approval, "Apply changes")) { Finish(1602); return; }
            window.SetStatus(approval, working: true);
            window.Update();
            engine.Apply(window.Handle);
        }
        catch (Exception error) { Finish(1603, error.Message); }
    });

    protected override void OnProgress(ProgressEventArgs args) => Post(() => window.ShowProgress(args.OverallPercentage));

    protected override void OnExecuteFilesInUse(ExecuteFilesInUseEventArgs args)
    {
        lockFailure = "A process opened a package file during setup. Close the process or retry with permission to release the file. Details: " + string.Join(", ", args.Files);
        engine.Log(LogLevel.Error, lockFailure);
        args.Result = Result.Cancel;
    }

    protected override void OnApplyComplete(ApplyCompleteEventArgs args) => Post(() =>
    {
        if (args.Status < 0) { Finish(args.Status, lockFailure ?? "Windows could not complete RokoRAG Setup. See the installer log for details."); return; }
        try
        {
            if (action == LaunchAction.Uninstall && ownsStop)
            {
                MaintenanceStop.Clear();
                ownsStop = false;
            }
            if (args.Restart != ApplyRestart.None)
            {
                Finish(3010, "Restart Windows to finish installing the required components.");
                return;
            }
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
        if (!ownsStop) return;
        MaintenanceStop.Restore();
        ownsStop = false;
    }

    void ReleaseStartupLock() { startupLock?.Dispose(); startupLock = null; }

    void ReleaseMaintenanceLock() { ReleaseStartupLock(); maintenanceLock?.Dispose(); maintenanceLock = null; }

    void Finish(int code, string? message = null)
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
                if (result is 1223 or 1602)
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
                    window.SetWizardActions(message, ("Close", Quit));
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
