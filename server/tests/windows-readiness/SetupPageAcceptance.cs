using System.Reflection;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Threading;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Exercise the actual wizard layout without opening the installed deployment or
// invoking a clipboard or file dialog on the developer's desktop.
internal static class SetupPageAcceptance
{
    internal static void Run(string directory, Exception readinessFailure)
    {
        Exception? failure = null;
        var thread = new Thread(() =>
        {
            try { CheckPages(directory, readinessFailure); }
            catch (Exception error) { failure = error; }
        });
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        if (failure != null) throw new Exception("Setup page acceptance failed.", failure);
        Console.WriteLine("Verified HTTPS choices, cancellation, Back and Review, resource labels, and persistent install failures.");
    }

    static void CheckPages(string directory, Exception readinessFailure)
    {
        var host = new WindowsHost(2, 8UL << 30, (ulong)(5.3 * (1L << 30)));
        var fresh = new SetupInstallation.Resources(4096, 2, "", "");
        var custom = SetupInstallation.Resources.FromProfile(new DeploymentProfile("test", directory, 4353, null,
            new JsonObject { ["settings"] = new JsonObject() }));
        string small = SetupWindow.PcReadiness(host, fresh), resumed = SetupWindow.PcReadiness(host, custom);
        if (!small.Contains("Windows has 8 GiB") || !small.Contains("WSL Containers is configured to use 4 GiB of RAM and 2 processors") ||
            !small.Contains("Windows currently has") || !resumed.Contains($"{4353:N0} MiB") || !resumed.Contains("WSL default"))
            throw new Exception("Host capacity and selected WSL settings were not reported separately.");

        var window = new SetupWindow(false);
        const BindingFlags instance = BindingFlags.DeclaredOnly | BindingFlags.NonPublic | BindingFlags.Instance;
        void Call(string method, params object[] args) => typeof(SetupWindow).GetMethod(method, instance)!.Invoke(window, args);
        Call("ShowDeploymentProgress", new SetupInstallation.Status("images", Activity:
            "Pulling percona-distribution-postgresql image (2 of 4) · 0:12 elapsed\nlayer A: Downloading\nlayer B: Extracting"));
        if (!window.Feedback.Text.Contains("(2 of 4)") || !window.Feedback.Text.Contains("0:12 elapsed") ||
            window.PullLayers.Visibility != Visibility.Visible || !window.PullLayers.Text.EndsWith("layer B: Extracting"))
            throw new Exception("Setup did not display the pull heading and rolling layer output.");
        Call("ShowDeploymentProgress", new SetupInstallation.Status("database"));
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
        Set("busy", true);
        Page(7);
        CheckUninstall();
        Set("busy", false);
        Page(8);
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
            Call("Render");
            if (window.Heading.Text != "Install" || window.Feedback.Text.Length != 0 ||
                window.Fields.Children.OfType<Button>().Any()) throw new Exception("Retry retained the previous failure.");
            Call("ShowInstallFailure", operation, error);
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
        window.Close();
    }
}
