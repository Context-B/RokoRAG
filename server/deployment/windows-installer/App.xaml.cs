using System.IO;
using System.Text.Json;
using System.Windows;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        if (PackageLayout.InstalledSource == null ||
            !File.Exists(Path.Combine(AppContext.BaseDirectory, "installer-manifest.json")))
        {
            if (e.Args is [] or ["--control"])
                MessageBox.Show("Open RokoRAG-Setup.exe in File Explorer. Select Install, then Launch. The setup executable supplies the release files this wizard needs.",
                    "Start from the RokoRAG installer", MessageBoxButton.OK, MessageBoxImage.Information);
            Shutdown(2);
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
        new SetupWindow(e.Args is ["--control"]).Show();
    }
}
