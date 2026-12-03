using RokoRAG.Setup;
using System.Security.Principal;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Threading;

internal static class ElevatedLaunchAcceptance
{
    internal static void Run()
    {
        foreach (var mode in new[] { "--review-quick", "--review-advanced" })
        {
            string[] args = ["--installer-maintenance", mode, "--from-control"];
            if (!ElevatedLaunch.IsInteractive(args) || ElevatedLaunch.Navigation(args) != string.Join(" ", args))
                throw new Exception("The update review selection was lost.");
        }
        if (ElevatedLaunch.Navigation(["--control"]) != "--control" ||
            ElevatedLaunch.Navigation(["--from-bootstrapper", "--run-host"]) != "--from-bootstrapper" ||
            ElevatedLaunch.IsInteractive(["--run-upgrade-host"]) || ElevatedLaunch.IsInteractive(["--start"]))
            throw new Exception("Interactive and machine operations were mixed.");

        // Resolve the actual desktop using the same background apartment as the
        // recovery UI. Do not launch or activate the developer's running setup.
        var desktop = Task.Run(ElevatedLaunch.ResolveDesktop).GetAwaiter().GetResult();
        if (!ElevatedLaunch.IsAdministrator())
        {
            using var self = WindowsIdentity.GetCurrent();
            if (self.User!.Value != desktop.Sid || !string.Equals(desktop.Launcher,
                MaintenanceStop.Launcher, StringComparison.OrdinalIgnoreCase))
                throw new Exception("The launcher did not resolve to the desktop user's installation.");
        }
        Console.WriteLine("Desktop identity, launcher location, and recovery arguments verified.");
        var ui = new Thread(CheckRecoveryWindow);
        ui.SetApartmentState(ApartmentState.STA);
        ui.Start();
        ui.Join();
    }

    static void CheckRecoveryWindow()
    {
        // Supply the UI context normally installed by Application.Run so async
        // click handlers resume on this test's STA dispatcher.
        SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext());
        int launches = 0;
        bool published = false;
        var window = new ElevatedLaunchWindow(["--installer-maintenance", "--review-advanced"], (args, _) =>
        {
            if (Interlocked.Increment(ref launches) == 1) throw new IOException("Desktop unavailable.");
            return "desktop-user";
        }, (sid, control) => sid == "desktop-user" && !control && published)
        { Opacity = 0, ShowInTaskbar = false, ShowActivated = false };
        window.Show();
        var panel = (StackPanel)window.Content;
        var heading = (TextBlock)panel.Children[0];
        var status = (TextBlock)panel.Children[2];
        var actions = (StackPanel)panel.Children[3];
        var reopen = (Button)actions.Children[1];
        if (!heading.Text.Contains("opened as administrator") || reopen.Content.ToString() != "_Reopen without administrator privileges")
            throw new Exception("Elevated launch did not explain the stop and offer recovery.");
        reopen.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        PumpUntil(() => reopen.IsEnabled);
        if (!window.IsVisible || !status.Text.Contains("File Explorer") || !Equals(reopen.Content, "_Retry without administrator privileges"))
            throw new Exception("Failed recovery must leave a retry and manual instructions.");
        reopen.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        PumpUntil(() => Volatile.Read(ref launches) == 2);
        if (!window.IsVisible || reopen.IsEnabled || !status.Text.StartsWith("Reopening Setup"))
            throw new Exception("The recovery window closed before the desktop wizard was ready.");
        published = true;
        PumpUntil(() => !window.IsVisible);
        Console.WriteLine("Recovery explanation, fallback, retry, and readiness acknowledgement verified.");
    }

    static void PumpUntil(Func<bool> condition)
    {
        var until = DateTime.UtcNow.AddSeconds(5);
        while (!condition())
        {
            if (DateTime.UtcNow >= until) throw new TimeoutException("Recovery UI did not reach the expected state.");
            Dispatcher.CurrentDispatcher.Invoke(() => { }, DispatcherPriority.Background);
            Thread.Sleep(10);
        }
    }
}
