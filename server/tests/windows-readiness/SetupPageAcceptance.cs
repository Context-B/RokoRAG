using System.Reflection;
using System.ComponentModel;
using System.Diagnostics;
using Microsoft.Win32;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Threading;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Exercise the actual wizard layout without opening the installed deployment or
// invoking a clipboard or file dialog on the developer's desktop.
internal static class SetupPageAcceptance
{
    internal static void Run(string directory, Exception readinessFailure, JsonObject? plan = null)
    {
        Exception? failure = null;
        var thread = new Thread(() =>
        {
            try { CheckPages(directory, readinessFailure, plan); }
            catch (Exception error) { failure = error; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        if (failure != null) throw new Exception("Setup page acceptance failed.", failure);
        Console.WriteLine("Verified HTTPS choices, cancellation, Back and Review, resource labels, and persistent install failures.");
    }

    static void CheckProcessorEditor(SetupWindow window)
    {
        // Exercise the four-core layout from the report independently of the test PC.
        using var source = new HwndSource(new HwndSourceParameters("Processor input fixture") { WindowStyle = 0 });
        var memory = window.ResourceNumberBox("8192", 4);
        source.RootVisual = memory;
        memory.Select(0, 0);
        memory.SelectedText = "7";
        memory.Measure(new Size(200, 48));
        memory.Arrange(new Rect(memory.DesiredSize));
        memory.UpdateLayout();
        if (memory.Text != "78192" || memory.MaxLength != 5 ||
            memory.Template.FindName("PART_ContentHost", memory) is not ScrollViewer view ||
            view.ViewportWidth <= 0 || view.ScrollableWidth > 0)
            throw new Exception("The memory editor cannot display a full intermediate edit on an 8192 MiB host.");
        memory.Select(1, 1);
        memory.SelectedText = "";
        if (memory.Text != "7192") throw new Exception("Removing the old memory digit lost the replacement.");
        foreach (int maximum in new[] { 4, 32 })
        {
            var box = window.ResourceNumberBox(maximum.ToString(), maximum.ToString().Length);
            var row = (Panel)window.ProcessorEditor(box, maximum);
            source.RootVisual = row;
            box.ApplyTemplate();
            if (box.Template.FindName("PART_ContentHost", box) is not ScrollViewer || box.MinWidth < 60)
                throw new Exception("Processor text lacks an unobstructed editing area.");
            var arrows = row.Children.OfType<Button>().ToArray();
            if (arrows[0].IsEnabled || !arrows[1].IsEnabled) throw new Exception("Maximum processor limit lost.");
            box.SelectAll();
            box.SelectedText = "";
            if (!arrows[0].IsEnabled || arrows[1].IsEnabled) throw new Exception("Blank must select WSL default.");
            box.SelectedText = maximum == 4 ? "3" : "12";
            if (box.Text != (maximum == 4 ? "3" : "12")) throw new Exception("A cleared processor field cannot be edited.");
            void KeyPress(Key key) => box.RaiseEvent(new KeyEventArgs(Keyboard.PrimaryDevice, source, 0, key)
                { RoutedEvent = Keyboard.PreviewKeyDownEvent });
            KeyPress(Key.Up);
            if (box.Text != (maximum == 4 ? "4" : "13")) throw new Exception("Up did not increment processors.");
            box.Text = "1";
            KeyPress(Key.Down);
            if (box.Text != "") throw new Exception("Down from one did not restore WSL default.");
            arrows[0].RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (box.Text != "1") throw new Exception("Increment from default must select one processor.");
            arrows[1].RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (box.Text != "") throw new Exception("Decrement from one must select WSL default.");
        }
    }

    static void CheckWslDiagnostics()
    {
        // Keep each failure distinguishable on Check this PC and in saved diagnostics.
        var minimum = new Version(3, 0, 5);
        string? Probe(string version, params Microsoft.WSL.Containers.Component[] missing) =>
            SetupInstallation.CheckWsl("wslc.exe", minimum, _ => true, () => version, () => missing);
        if (SetupInstallation.CheckWsl("wslc.exe", minimum, _ => false, () => throw new Exception("Legacy prompt"),
                () => [])?.Contains("wslc.exe") != true ||
            Probe("WSL 3.0.4.0")?.Contains("3.0.4.0") != true ||
            Probe("unknown")?.Contains("could not read") != true ||
            Probe("WSL 3.0.5.0", Microsoft.WSL.Containers.Component.VirtualMachinePlatform)?.Contains("VirtualMachinePlatform") != true ||
            Probe(string.Join("\0", "WSL 3.0.5.0".ToCharArray())) != null)
            throw new Exception("The WSL diagnostic did not distinguish missing tools, versions and SDK components.");
    }

    static void CheckRestart(string directory)
    {
        // Stand in for the user's hive. No real RunOnce entry is created.
        string fixture = @"Software\RokoRAG-Restart-Test-" + Guid.NewGuid().ToString("N");
        try
        {
            using var user = Registry.CurrentUser.CreateSubKey(fixture);
            using var restricted = Registry.CurrentUser.OpenSubKey(fixture, writable: false)!;
            var blocked = new SetupWindow(false);
            blocked.ShowRestart("WSL requires a restart.", restricted);
            if (!blocked.Feedback.Text.Contains("could not schedule automatic resume") ||
                !blocked.Feedback.Text.Contains("Start → Power → Restart"))
                throw new Exception("Setup lost the manual restart instructions when RunOnce was blocked.");
            blocked.Close();
            foreach (var (advanced, restore, mode) in new[] {
                (false, false, "--resume-prerequisites"), (true, false, "--resume-prerequisites-advanced"),
                (true, true, "--resume-prerequisites-restore") })
            {
                if (!advanced && !restore)
                {
                    var original = new SetupWindow(false);
                    original.ShowRestart("WSL requires a restart.", user);
                    original.Cancel.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                }
                else SetupInstallation.ResumeAtSignIn(user, advanced, restore);
                // Repeatedly close without pressing Restart now. A fresh wizard
                // must not offer configuration or start another WSL update.
                foreach (var launch in new[] { "first", "second", "third" })
                {
                    using var hive = Registry.CurrentUser.OpenSubKey(fixture, writable: true)!;
                    // RunOnce also fires on a plain sign-out/sign-in. Simulate
                    // the consumed entry and resume argument on the second launch.
                    bool signIn = launch == "second";
                    if (signIn)
                    {
                        using var consumed = hive.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true)!;
                        consumed.DeleteValue("RokoRAGSetup");
                    }
                    var wizard = new SetupWindow(false, prerequisiteResume: signIn ? mode : null);
                    if (!wizard.TryShowPendingRestart(hive) || wizard.Heading.Text != "Restart Windows to continue" ||
                        wizard.Next.IsEnabled || wizard.Back.Visibility != Visibility.Collapsed ||
                        !wizard.Feedback.Text.Contains("Start → Power → Restart") ||
                        !wizard.Fields.Children.OfType<Button>().Any(b => b.IsEnabled && Equals(b.Content, "_Restart now")))
                        throw new Exception($"The {launch} relaunch did not return to the restart prompt.");
                    wizard.Cancel.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                }
                using var reopened = Registry.CurrentUser.OpenSubKey(fixture)!;
                using var run = reopened.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce")!;
                if (SetupInstallation.RestartStatus(reopened) != (mode, false) ||
                    (string?)run.GetValue("RokoRAGSetup") != $"\"{Environment.ProcessPath}\" {mode}")
                    throw new Exception("Reopening Setup lost the pending restart or selected installation mode.");
                // Simulate a previous boot in the persisted record. It must be
                // recognized even if RunOnce was blocked and Setup opened manually.
                using var product = user.OpenSubKey(@"Software\Context B\RokoRAG", true)!;
                product.SetValue("PendingWslRestart", $"{Guid.NewGuid():D} {mode}");
                var resumed = new SetupWindow(false, prerequisiteResume: mode);
                if (resumed.TryShowPendingRestart(user) || SetupInstallation.RestartStatus(user) != (mode, true))
                    throw new Exception("The resumed prerequisite check would loop on restart.");
                resumed.Close();
                var manual = new SetupWindow(false);
                if (manual.TryShowPendingRestart(user))
                    throw new Exception("A manual launch after a verified reboot requested a second restart.");
                manual.Close();
                SetupInstallation.CompleteRestart(user);
                if (SetupInstallation.RestartStatus(user) != (null, false))
                    throw new Exception("Successful prerequisite verification retained the restart request.");
            }
        }
        finally { Registry.CurrentUser.DeleteSubKeyTree(fixture, false); }

        // Drive the real button and process reader without requesting a Windows reboot.
        var window = new SetupWindow(false);
        string cmd = Path.Combine(Environment.SystemDirectory, "cmd.exe");
        int attempts = 0, approvals = 0;
        Task Simulate(ProcessStartInfo command)
        {
            if (command.FileName != Path.Combine(Environment.SystemDirectory, "shutdown.exe") || command.Arguments != "/r /t 0")
                throw new Exception("Unexpected restart command.");
            if (command.UseShellExecute)
            {
                if (command.Verb != "runas") throw new Exception("Missing approval prompt.");
                approvals++;
                return attempts switch
                {
                    1 => throw new Win32Exception(5, "Test policy denied restart"),
                    2 => throw new Win32Exception(1223),
                    5 => Task.CompletedTask,
                    _ => throw new Exception("Unexpected request for administrator approval.")
                };
            }
            if (attempts == 2) throw new Win32Exception(1314);
            // Only run a harmless stand-in, never the production executable or verb.
            return SetupWindow.RunRestartCommand(new ProcessStartInfo(
                attempts == 4 ? Path.Combine(directory, "missing-restart.exe") : cmd,
                attempts == 3 ? "/d /c exit 17" : "/d /c exit 5")
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true
            });
        }
        var button = window.AddRestartButton(() =>
        {
            attempts++;
            return SetupWindow.RequestRestart(Simulate);
        });
        foreach (string outcome in new[] { "Test policy denied restart", "approval was canceled", "exit code 17", "missing-restart.exe", "Restart requested" })
        {
            int previous = attempts;
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            if (button.IsEnabled || window.Feedback.Text != "Requesting a Windows restart…")
                throw new Exception("Restart did not immediately acknowledge the pending request.");
            var wait = System.Diagnostics.Stopwatch.StartNew();
            while (window.Feedback.Text.StartsWith("Requesting") && wait.Elapsed < TimeSpan.FromSeconds(5))
                Dispatcher.CurrentDispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
            bool failed = outcome != "Restart requested";
            if (attempts != previous + 1 || !window.Feedback.Text.Contains(outcome) ||
                button.IsEnabled != failed || (failed && (!window.Feedback.Text.Contains("Start → Power → Restart") ||
                    !window.Feedback.Text.Contains("restart Windows manually"))))
                throw new Exception("Unexpected restart result: " + window.Feedback.Text);
        }
        if (approvals != 3) throw new Exception("Only permission failures should request elevation.");
        SetupWindow.RequestRestart(command => command.UseShellExecute
            ? throw new Exception("An ordinary restart prompted for approval.") : Task.CompletedTask).GetAwaiter().GetResult();
        window.Close();
    }

    static void CheckPages(string directory, Exception readinessFailure, JsonObject? plan)
    {
        var host = new WindowsHost(2, 8UL << 30, (ulong)(5.3 * (1L << 30)));
        var fresh = new SetupInstallation.Resources(4096, 2, "", "");
        var custom = SetupInstallation.Resources.FromProfile(new DeploymentProfile("test", directory, 4353, null,
            new JsonObject { ["settings"] = new JsonObject() }));
        string small = SetupWindow.PcReadiness(host, fresh), resumed = SetupWindow.PcReadiness(host, custom);
        if (!small.Contains("Windows has 8 GiB") || !small.Contains("WSL Containers is configured to use 4 GiB of RAM and 2 processors") ||
            !small.Contains("Windows currently has") || !resumed.Contains($"{4353:N0} MiB") || !resumed.Contains("WSL default"))
            throw new Exception("Host capacity and selected WSL settings were not reported separately.");

        CheckWslDiagnostics();
        CheckRestart(directory);
        var window = new SetupWindow(false);
        CheckProcessorEditor(window);
        const BindingFlags instance = BindingFlags.DeclaredOnly | BindingFlags.NonPublic | BindingFlags.Instance;
        void Call(string method, params object[] args) => typeof(SetupWindow).GetMethod(method, instance)!.Invoke(window, args);
        Call("ShowDeploymentProgress", new SetupInstallation.Status("images", Activity:
            "Pulling percona-distribution-postgresql image (2 of 4) · 0:12 elapsed\nlayer A: Downloading\nlayer B: Extracting"));
        if (!window.Feedback.Text.Contains("(2 of 4)") || !window.Feedback.Text.Contains("0:12 elapsed") ||
            window.PullLayers.Visibility != Visibility.Visible || !window.PullLayers.Text.EndsWith("layer B: Extracting"))
            throw new Exception("Setup did not display the pull heading and rolling layer output.");
        Call("ShowDeploymentProgress", new SetupInstallation.Status("services", Activity: MigrationEvents.Waiting));
        if (window.MigrationDuration.Visibility != Visibility.Visible || window.MigrationActions.Visibility != Visibility.Collapsed)
            throw new Exception("A quiet migration should show elapsed time without requesting intervention.");
        Call("ShowDeploymentProgress", new SetupInstallation.Status("services", Activity: MigrationEvents.Unavailable));
        if (window.MigrationActions.Visibility != Visibility.Visible || window.MigrationActions.Children.OfType<Button>().Count() != 2)
            throw new Exception("Missing migration reconnect or diagnostics action.");
        Call("ShowDeploymentProgress", new SetupInstallation.Status("database"));
        if (window.MigrationActions.Visibility != Visibility.Collapsed || window.MigrationDuration.Visibility != Visibility.Collapsed)
            throw new Exception("Migration status remained visible after the worker continued.");
        if (window.PullLayers.Visibility != Visibility.Collapsed)
            throw new Exception("Stale layer output remained visible after the image stage.");
        typeof(SetupWindow).GetField("draftResources", instance)!.SetValue(window, fresh);
        void Set(string field, object value) => typeof(SetupWindow).GetField(field, instance)!.SetValue(window, value);
        void Page(int number) { Set("step", number); Call("Render"); }
        void CheckUninstall()
        {
            if (window.WizardPage.Visibility != Visibility.Visible || window.Uninstall.Visibility != Visibility.Visible ||
                !window.Uninstall.IsEnabled) throw new Exception("The setup page lost its Uninstall action.");
        }
        Page(0);
        CheckUninstall();
        Call("SetInstalling", true);
        Page(7);
        if (window.Uninstall.Visibility != Visibility.Collapsed)
            throw new Exception("Uninstall was available during installation.");
        // A queued activation must return before resolving the uninstall bundle.
        // Invalid fixture metadata makes a missed guard observable without starting a process.
        Set("launchingBundle", "invalid fixture metadata");
        Activate(window.Uninstall);
        if (window.Feedback.Text.Length != 0)
            throw new Exception("An uninstall activation was handled during installation.");
        Page(8);
        Call("SetInstalling", false);
        CheckUninstall();
        var finishActions = window.Fields.Children.OfType<Button>().Select(button => button.Content?.ToString()).ToArray();
        if (!finishActions.Contains("_Copy diagnostics") || !finishActions.Contains("Save _diagnostics"))
            throw new Exception("The Finish page must offer both diagnostic export actions.");
        // Exercise the WPF activation paths in an unshown wizard. Pump its
        // dispatcher so an accepted or canceled decision finishes before assertions.
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        void Activate(ButtonBase button, bool keyboard = false)
        {
            if (keyboard)
                typeof(ButtonBase).GetMethod("OnAccessKey", BindingFlags.NonPublic | BindingFlags.Instance)!
                    .Invoke(button, new[] { Activator.CreateInstance(typeof(AccessKeyEventArgs),
                        BindingFlags.Instance | BindingFlags.NonPublic, null, new object[] { "X", false, false }, null) });
            else
                typeof(ButtonBase).GetMethod("OnClick", BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(button, null);
            Dispatcher.CurrentDispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
        }
        RadioButton Option(int index) => window.Fields.Children.OfType<RadioButton>().ElementAt(index);
        void Selected(int index)
        {
            if (window.Fields.Children.OfType<RadioButton>().Count(radio => radio.IsChecked == true) != 1 ||
                Option(index).IsChecked != true) throw new Exception("Unexpected HTTPS selection.");
        }
        Set("advanced", true);
        Set("useGeneratedCertificate", true);
        Set("address", "127.0.0.1");
        Set("port", 9443);
        Page(4);
        Selected(0);
        foreach (bool keyboard in new[] { false, true })
        {
            foreach (int index in new[] { 1, 2 })
            {
                Activate(Option(index), keyboard);
                if (window.DecisionPage.Visibility != Visibility.Visible) throw new Exception($"Certificate form {index} did not open (keyboard={keyboard}): {window.Feedback.Text}");
                Activate(window.DecisionCancel);
                Selected(0);
            }
        }
        // A validated ACME hostname normally resolves to this machine through
        // customer DNS. Render that draft without depending on external DNS.
        Set("address", "console.example.org");
        Set("acmeSelection", new AcmeSettings("console.example.org", "test@example.org", "fixture-token"));
        Page(4);
        Selected(2);
        Page(5);
        Activate(window.Back);
        Selected(2);
        Page(6);
        if (!window.Description.Text.Contains("Let's Encrypt for console.example.org") ||
            !window.Description.Text.Contains("https://console.example.org:9443")) throw new Exception("Review lost the HTTPS choice.");
        // Stand in for a successfully validated PEM; the page must keep its
        // identity visible even after another form is opened and canceled.
        typeof(SetupWindow).GetField("acmeSelection", instance)!.SetValue(window, null);
        Set("suppliedCertificate", new CertificateInput("preview.pem", "key.pem", "", "", false));
        Set("certificateSummary", "CN=preview. Expires tomorrow.");
        Page(4);
        Selected(1);
        Activate(Option(2));
        Activate(window.DecisionCancel);
        Selected(1);
        if (!window.Fields.Children.OfType<TextBlock>().Any(label => label.Visibility == Visibility.Visible &&
            label.Text.Contains("preview.pem") && label.Text.Contains("CN=preview"))) throw new Exception("Certificate identity is missing.");
        Activate(Option(0), keyboard: true);
        Selected(0);
        Page(6);
        if (!window.Description.Text.Contains("Certificate: Generated on this PC")) throw new Exception("Review retained the imported certificate.");
        Page(7);
        var waiting = new SetupInstallation.Status("services", Activity: "Waiting for Docling to become ready. Last checked at 10:03:12.");
        Call("ShowDeploymentProgress", waiting);
        string expected = "Starting and checking application services…\n" + waiting.Activity;
        if (window.Feedback.Text != expected) throw new Exception("The current service check is missing below the stage.");
        Call("ShowDeploymentProgress", waiting);
        if (window.Feedback.Text != expected) throw new Exception("Polling changed the last reported check.");
        Call("ShowDeploymentProgress", waiting with { Activity = "Starting Keycloak" });
        if (!window.Feedback.Text.EndsWith("\nStarting Keycloak")) throw new Exception("The latest service action is missing.");
        Call("ShowDeploymentProgress", new SetupInstallation.Status("verifying"));
        if (window.Feedback.Text != "Checking the Console address…") throw new Exception("The previous service action survived a stage change.");
        var layout = (FrameworkElement)window.Content;
        var area = new Size(780, 600);
        void CheckFailure(string operation, Exception error)
        {
            Call("SetInstalling", true);
            Call("Render");
            if (window.Uninstall.Visibility != Visibility.Collapsed)
                throw new Exception("Retry exposed the Uninstall action.");
            if (window.Heading.Text != "Install" || window.Feedback.Text.Length != 0 ||
                window.Fields.Children.OfType<Button>().Any()) throw new Exception("Retry retained the previous failure.");
            Call("ShowInstallFailure", operation, error);
            Call("SetInstalling", false);
            CheckUninstall();
            layout.Measure(area);
            layout.Arrange(new Rect(area));
            layout.UpdateLayout();
            var actions = window.Fields.Children.OfType<Button>().ToArray();
            double Top(UIElement element) => element.TranslatePoint(new Point(), layout).Y;
            if (window.Heading.Text != "Installation failed" || !window.Description.Text.StartsWith(error.Message) ||
                !window.Description.Text.Contains(operation) || actions.Length != 3 || window.Next.Content?.ToString() != "_Retry" ||
                window.Description.ActualHeight <= 0 || Top(window.Heading) >= Top(window.Description) ||
                Top(window.Description) + window.Description.ActualHeight > Top(actions[0]) || Top(actions[0]) >= area.Height)
                throw new Exception("The install failure was not visible above its actions.");
            string detail = window.Description.Text;
            foreach (string confirmation in new[] { "Diagnostics copied.", "Diagnostics saved." })
            {
                Call("ConfirmDiagnostics", confirmation);
                if (window.Heading.Text != "Installation failed" || window.Description.Text != detail || window.Feedback.Text != confirmation)
                    throw new Exception("Diagnostics confirmation obscured the failure.");
            }
        }

        Directory.CreateDirectory(Path.Combine(directory, "images"));
        File.WriteAllText(Path.Combine(directory, "images", "local-images.tar"), "damaged fixture");
        try
        {
            Installation.VerifyReleaseFiles(directory, new JsonObject { ["files"] = new JsonObject { ["images/local-images.tar"] = new string('0', 64) } });
            throw new Exception("Damaged archive passed verification.");
        }
        catch (InvalidDataException error) { CheckFailure("Staging and verifying the release", error); }
        CheckFailure("Waiting for deployment readiness", readinessFailure);
        void CheckInstallUpdateLabel()
        {
            if (!Equals(window.Next.Content, "_Install update"))
                throw new Exception($"Unexpected update review button label: {window.Next.Content}");
        }
        foreach (string outcome in new[] { "ready", "space", "failure" })
        {
            using var releaseCheck = new ManualResetEventSlim();
            var resources = new SetupInstallation.Resources(12288, 2, "", "", PostgresMiB: 2364, EmbeddingMiB: 512);
            var review = window.ReviewUpdate((new("previous", "1", "previous"), new("target", "2", "target")), resources, () =>
            {
                if (!releaseCheck.Wait(TimeSpan.FromSeconds(10))) throw new TimeoutException("Review did not render.");
                if (plan != null)
                {
                    var stack = plan.DeepClone().AsObject();
                    var postgres = stack["services"]!["postgres"]!.AsObject();
                    if (outcome == "failure") postgres["shm_szie"] = "211m";
                    Runtime.Validate(stack);
                    if (!Runtime.ContainerMemoryArguments(postgres).SequenceEqual(new[] { "--memory", "2364m", "--shm-size", "211m" }))
                        throw new Exception("The container launcher lost the reviewed PostgreSQL limits.");
                    postgres.Remove("shm_size");
                    Runtime.Validate(stack);
                }
                if (outcome == "failure") throw new IOException("Image cache unavailable.");
                return ("Review details", [new UpgradeCoordinator.DriveBudget(@"C:\", outcome == "ready" ? UpgradeCoordinator.DriveBudget.Buffer + 1 : 0, 1, 0, 0, 0, 0)]);
            });
            CheckInstallUpdateLabel();
            var minimum = new Size(window.MinWidth - 16, window.MinHeight - 40);
            layout.Measure(minimum);
            layout.Arrange(new Rect(minimum));
            layout.UpdateLayout();
            double statusTop = window.ReviewStatus.TranslatePoint(new Point(), layout).Y;
            double installTop = window.Next.TranslatePoint(new Point(), layout).Y;
            if (window.Uninstall.Visibility != Visibility.Collapsed) throw new Exception("Update review exposed Uninstall while checking.");
            if (review.IsCompleted || window.Next.IsEnabled || window.ReviewStatus.Visibility != Visibility.Visible ||
                !window.ReviewProgress.IsIndeterminate || window.ReviewProgress.ActualHeight <= 0 ||
                statusTop < 0 || statusTop + window.ReviewStatus.ActualHeight > installTop || installTop >= minimum.Height)
                throw new Exception("Update review did not show progress above Install at the minimum window size.");
            releaseCheck.Set();
            var frame = new DispatcherFrame();
            review.GetAwaiter().OnCompleted(() => frame.Continue = false);
            Dispatcher.PushFrame(frame);
            review.GetAwaiter().GetResult();
            CheckInstallUpdateLabel();
            CheckUninstall();
            if (outcome == "ready" && !window.Fields.Children.OfType<TextBlock>().Any(block =>
                block.Text.StartsWith("⚠") && System.Windows.Automation.AutomationProperties.GetName(block).StartsWith("Warning:")))
                throw new Exception($"Review lost the accessible embedding budget advisory. {window.ReviewStatusText.Text}");
            if (window.ReviewProgress.IsIndeterminate || window.Next.IsEnabled != (outcome == "ready") ||
                window.ReviewStatus.Visibility != (outcome == "ready" ? Visibility.Collapsed : Visibility.Visible) ||
                (outcome == "space" && !window.ReviewStatusText.Text.Contains("Free another")) ||
                (outcome == "failure" && !window.ReviewStatusText.Text.Contains(plan == null ? "Image cache unavailable" : "unsupported service setting shm_szie")))
                throw new Exception($"Unexpected update review result for {outcome}.");
            if (outcome == "space")
            {
                releaseCheck.Reset();
                Activate(window.Fields.Children.OfType<Button>().Single(b => Equals(b.Content, "_Recheck disk space")));
                if (window.Uninstall.Visibility != Visibility.Collapsed)
                    throw new Exception("Disk-space recheck exposed Uninstall.");
                releaseCheck.Set();
                var timeout = System.Diagnostics.Stopwatch.StartNew();
                while (window.Uninstall.Visibility != Visibility.Visible && timeout.Elapsed < TimeSpan.FromSeconds(5))
                    Dispatcher.CurrentDispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
                CheckUninstall();
            }
        }
        // Finish a superseded check while the newer visit still owns the wizard.
        using var oldGate = new ManualResetEventSlim();
        using var currentGate = new ManualResetEventSlim();
        Task Check(ManualResetEventSlim gate) => window.ReviewUpdate((new("previous", "1", "previous"), new("target", "2", "target")), null, () =>
        {
            if (!gate.Wait(TimeSpan.FromSeconds(10))) throw new TimeoutException("Review fixture stalled.");
            return ("Review details", []);
        });
        void FinishCheck(Task task, ManualResetEventSlim gate)
        {
            var frame = new DispatcherFrame();
            task.GetAwaiter().OnCompleted(() => frame.Continue = false);
            gate.Set();
            Dispatcher.PushFrame(frame);
            task.GetAwaiter().GetResult();
        }
        var old = Check(oldGate);
        var current = Check(currentGate);
        FinishCheck(old, oldGate);
        if (window.Uninstall.Visibility != Visibility.Collapsed)
            throw new Exception("A superseded check exposed Uninstall during the current review.");
        FinishCheck(current, currentGate);
        CheckInstallUpdateLabel();
        CheckUninstall();
        window.Close();
    }
}
