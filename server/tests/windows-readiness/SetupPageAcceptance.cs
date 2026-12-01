using System.Reflection;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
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
        Console.WriteLine("Verified Windows and WSL resource labels and persistent install failures at 780 × 600.");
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
        typeof(SetupWindow).GetField("draftResources", instance)!.SetValue(window, fresh);
        typeof(SetupWindow).GetField("step", instance)!.SetValue(window, 7);
        var layout = (FrameworkElement)window.Content;
        var area = new Size(780, 600);
        void CheckFailure(string operation, Exception error)
        {
            Call("Render");
            if (window.Heading.Text != "Install" || window.Feedback.Text.Length != 0 ||
                window.Fields.Children.OfType<Button>().Any()) throw new Exception("Retry retained the previous failure.");
            Call("ShowInstallFailure", operation, error);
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
