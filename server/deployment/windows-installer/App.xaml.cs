using System.IO;
using System.Diagnostics;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        if (e.Args is ["--uninstall-deployment", var cleanup])
        {
            try
            {
                Console.OutputEncoding = new System.Text.UTF8Encoding(false);
                DeploymentUninstall.Run(cleanup);
                Shutdown();
            }
            catch (Exception error) { Console.Error.WriteLine(error.Message); Shutdown(1); }
            return;
        }
        if (e.Args is ["--measure-clean-install", var bytes] && long.TryParse(bytes, out long archiveBytes) && archiveBytes >= 0)
        {
            // Read the packaged release using the normal renderer without opening
            // a wizard or touching the build machine's installed deployment.
            try { Console.WriteLine(InstallationSpace.CleanInstallDataBytes(archiveBytes)); Shutdown(); }
            catch (Exception error) { Console.Error.WriteLine(error.Message); Shutdown(1); }
            return;
        }
        // An elevated account may have a different package layout and maintenance
        // journal. Recover before looking at either or claiming a wizard window.
        if (ElevatedLaunch.IsInteractive(e.Args) && ElevatedLaunch.IsAdministrator())
        {
            new ElevatedLaunchWindow(e.Args).Show();
            return;
        }
        if (PackageLayout.InstalledSource == null ||
            !File.Exists(Path.Combine(AppContext.BaseDirectory, "installer-manifest.json")))
        {
            if (e.Args is [] or ["--control"] or ["--from-bootstrapper"])
            {
                new Window
                {
                    Title = "Start from the RokoRAG installer", Width = 480, SizeToContent = SizeToContent.Height,
                    WindowStartupLocation = WindowStartupLocation.CenterScreen,
                    Content = new TextBlock { Text = "Open RokoRAG-Setup.exe in File Explorer. It supplies the release files this wizard needs.",
                        Margin = new Thickness(24), TextWrapping = TextWrapping.Wrap }
                }.Show();
                return;
            }
            Shutdown(2);
            return;
        }
        using var currentAccount = System.Security.Principal.WindowsIdentity.GetCurrent();
        var deploymentSid = MaintenanceStop.DeploymentSid;
        if (MaintenanceStop.Removing || deploymentSid == null || deploymentSid != currentAccount.User?.Value)
        {
            if (ElevatedLaunch.IsInteractive(e.Args))
                MessageBox.Show(MaintenanceStop.Removing ? "Uninstall is in progress. Reopen the installer to finish removal." :
                    deploymentSid == null ? "The installation registration is missing. Run RokoRAG Setup to repair it."
                    : $"The deployment belongs to Windows account {deploymentSid}. Use that account for maintenance. An administrator can remove RokoRAG from Installed apps or the setup bundle.",
                    "RokoRAG Setup");
            Shutdown(1);
            return;
        }
        if (e.Args is ["--run-host"] or ["--run-upgrade-host"])
        {
            // The wizard owns the write side of this anonymous pipe. No secrets are
            // put in argv or scheduler state.
            try { Shutdown(SetupInstallation.RunHost(JsonSerializer.Deserialize<InstallInputs>(Console.In.ReadToEnd()) ?? new(),
                maintenance: e.Args[0] == "--run-upgrade-host")); }
            catch (Exception) { Shutdown(1); }
            return;
        }
        if (e.Args is ["--start"])
        {
            try { SetupInstallation.Start(new()); Shutdown(); }
            catch (Exception) { Shutdown(1); }
            return;
        }
        bool control = e.Args is ["--control"];
        bool returnToControl = Array.IndexOf(e.Args, "--from-control") >= 0;
        if (control && SetupWindowSession.ActivateExisting(control: false, returnToControl: true))
        {
            Shutdown();
            return;
        }
        var session = new SetupWindowSession(control);
        if (!session.OwnsWindow)
        {
            session.ActivateWhenReady(returnToControl);
            session.Dispose();
            Shutdown();
            return;
        }
        var window = new SetupWindow(showControl: control,
            openUpdateReview: Array.Exists(e.Args, arg => arg is "--review-quick" or "--review-advanced"),
            reviewSettings: Array.IndexOf(e.Args, "--review-advanced") >= 0,
            prerequisiteResume: Array.Find(e.Args, ElevatedLaunch.PrerequisiteResume));
        window.SourceInitialized += (_, _) =>
        {
            var handle = new WindowInteropHelper(window).Handle;
            HwndSource.FromHwnd(handle).AddHook((IntPtr hwnd, int message, IntPtr wParam, IntPtr lParam, ref bool handled) =>
            {
                if (message != SetupWindowSession.ActivateMessage) return IntPtr.Zero;
                if (!control && wParam != IntPtr.Zero) returnToControl = true;
                if (window.WindowState == WindowState.Minimized) window.WindowState = WindowState.Normal;
                if (!window.Activate()) SetupAttention.Request(hwnd);
                handled = true;
                return IntPtr.Zero;
            });
        };
        window.Closed += (_, _) =>
        {
            session.Dispose();
            if (!control && returnToControl)
            {
                try { using var restarted = Process.Start(new ProcessStartInfo(MaintenanceStop.Launcher, "--control") { UseShellExecute = false }); }
                catch (System.ComponentModel.Win32Exception error) { Trace.TraceWarning(error.Message); }
            }
        };
        void PublishWhenReady(object? sender, EventArgs args)
        {
            window.ContentRendered -= PublishWhenReady;
            session.Publish(new WindowInteropHelper(window).Handle);
        }
        window.ContentRendered += PublishWhenReady;
        if (e.Args.Length > 0 && e.Args[0] is "--from-bootstrapper" or "--installer-maintenance")
        {
            string? bounds = Environment.GetEnvironmentVariable(SetupWindowPlacement.Variable);
            if (!string.IsNullOrEmpty(bounds))
            {
                window.WindowStartupLocation = WindowStartupLocation.Manual;
                var handle = new WindowInteropHelper(window).EnsureHandle();
                var previousMinimum = (window.MinWidth, window.MinHeight);
                // A desktop smaller than the normal minimum still gets a visible wizard.
                window.MinWidth = window.MinHeight = 0;
                SetupWindowPlacement.Restore(handle, bounds);
                window.MinWidth = Math.Min(previousMinimum.MinWidth, window.Width);
                window.MinHeight = Math.Min(previousMinimum.MinHeight, window.Height);
            }
            void NotifyWhenReady(object? sender, EventArgs args)
            {
                window.ContentRendered -= NotifyWhenReady;
                if (!window.IsActive) SetupAttention.Request(new WindowInteropHelper(window).Handle);
            }
            window.ContentRendered += NotifyWhenReady;
        }
        window.Show();
    }
}
