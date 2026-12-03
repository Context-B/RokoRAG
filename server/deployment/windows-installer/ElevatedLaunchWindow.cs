using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace RokoRAG.Setup;

// This window has no installation or maintenance callbacks. Closing it only
// dismisses the explanation, including when an update is already pending.
internal sealed class ElevatedLaunchWindow : Window
{
    public ElevatedLaunchWindow(string[] args) : this(args, ElevatedLaunch.Launch, ElevatedLaunch.Ready) { }

    internal ElevatedLaunchWindow(string[] args, Func<string[], CancellationToken, string> launch, Func<string, bool, bool> ready)
    {
        bool control = args is ["--control"];
        string name = control ? "RokoRAG Control" : "Setup";
        Title = control ? name : "RokoRAG Setup";
        Width = 560;
        SizeToContent = SizeToContent.Height;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        var panel = new StackPanel { Margin = new Thickness(24) };
        Content = panel;
        panel.Children.Add(new TextBlock { Text = $"{name} stopped because it was opened as administrator.",
            FontSize = 22, FontWeight = FontWeights.SemiBold, TextWrapping = TextWrapping.Wrap });
        panel.Children.Add(new TextBlock { Text = $"Reopen {name} as your signed-in Windows user to continue. Windows will ask for administrator approval when a step needs it.",
            Margin = new Thickness(0, 12, 0, 0), TextWrapping = TextWrapping.Wrap });
        var status = new TextBlock { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 12, 0, 0) };
        AutomationProperties.SetLiveSetting(status, AutomationLiveSetting.Polite);
        panel.Children.Add(status);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        panel.Children.Add(actions);
        var close = new Button { Content = "_Close", IsCancel = true, Padding = new Thickness(12, 5, 12, 5) };
        close.Click += (_, _) => Close();
        var reopen = new Button { Content = "_Reopen without administrator privileges", IsDefault = true, Margin = new Thickness(8, 0, 0, 0),
            Padding = new Thickness(12, 5, 12, 5) };
        actions.Children.Add(close);
        actions.Children.Add(reopen);
        var lifetime = new CancellationTokenSource();
        Closed += (_, _) => lifetime.Cancel();
        reopen.Click += async (_, _) =>
        {
            reopen.IsEnabled = false;
            status.Text = $"Reopening {name}…";
            // Bound shell automation and window publication together so a slow
            // or unresponsive Explorer cannot leave the operator waiting forever.
            using var attempt = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
            attempt.CancelAfter(TimeSpan.FromSeconds(20));
            try
            {
                var sid = await Task.Run(() => launch(args, attempt.Token)).WaitAsync(attempt.Token);
                while (!ready(sid, control))
                    await Task.Delay(200, attempt.Token);
                Close();
            }
            catch (Exception error)
            {
                if (lifetime.IsCancellationRequested) return;
                string reason = error switch
                {
                    OperationCanceledException => $"Windows did not confirm that {name} opened.",
                    FileNotFoundException => error.Message,
                    _ => $"Windows could not reopen {name} through your signed-in desktop."
                };
                System.Diagnostics.Trace.TraceWarning("Desktop handoff failed: {0}", error.Message);
                status.Text = $"{reason}\n\n" + (control
                    ? "Open RokoRAG Control from your Windows Start menu."
                    : "Open File Explorer from your Windows desktop. Find the downloaded RokoRAG-Setup.exe and double-click it. Choose Quick or Advanced again if prompted.");
                reopen.Content = "_Retry without administrator privileges";
                reopen.IsEnabled = true;
            }
        };
    }
}
