using System.Diagnostics;
using System.IO;
using System.Net.Mail;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

public partial class SetupWindow : Window
{
    readonly string[] steps = ["Welcome", "Check this PC", "Storage", "File access", "Secure address", "Administrator", "Review", "Install", "Finish"];
    readonly bool control;
    int step;
    string storage = SetupInstallation.DefaultStorage;
    string account = SetupInstallation.NativeServiceAccount ?? SetupInstallation.Account;
    string address = "";
    int port;
    uint memory = 8192;
    uint? cpus;
    string administrator = "", email = "";
    string? nativeSecret, administratorSecret;
    bool atSignIn, createLocalAccount, busy;
    bool updating;
    string? lastFailure;
    Action collect = () => { };

    public SetupWindow(bool showControl)
    {
        InitializeComponent();
        control = showControl || File.Exists(SetupInstallation.CompletedPath);
        Closing += (_, args) =>
        {
            if (busy && (updating || !SetupInstallation.IsRunning()))
            {
                args.Cancel = true;
                Feedback.Text = "Wait for the current Windows setup operation to finish before closing.";
            }
        };
        Loaded += async (_, _) =>
        {
            try
            {
                using var identity = WindowsIdentity.GetCurrent();
                if (new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator))
                {
                    Heading.Text = "Open Setup from your Windows Start menu";
                    Description.Text = "Setup runs as the Windows user who will use RokoRAG. Windows will ask for administrator approval only when needed.";
                    Back.IsEnabled = Next.IsEnabled = false;
                    return;
                }
                if (control) { ShowControl(); return; }
                await Task.Run(() => { address = SetupInstallation.SuggestAddress(); port = SetupInstallation.SuggestPort(); });
                Restore();
                Render();
            }
            catch (Exception error) { Feedback.Text = error.Message; }
        };
    }

    void Restore()
    {
        if (!File.Exists(SetupInstallation.ProfilePath)) return;
        var saved = JsonNode.Parse(File.ReadAllText(SetupInstallation.ProfilePath))!;
        address = (string)saved["ingress"]!["hostname"]!;
        port = (int)saved["ingress"]!["port"]!;
        storage = (string)saved["wsl_containers"]!["storage_path"]!;
        memory = (uint?)saved["wsl_containers"]!["memory_mb"] ?? 8192;
        cpus = (uint?)saved["wsl_containers"]!["cpu_count"];
        if (!File.Exists(SetupInstallation.ResumePath)) return;
        var resume = JsonSerializer.Deserialize<SetupInstallation.ResumeState>(File.ReadAllText(SetupInstallation.ResumePath));
        if (resume == null) return;
        atSignIn = resume.StartAtSignIn;
        createLocalAccount = resume.CreateLocalAccount;
        if (!SetupInstallation.HasNative) account = resume.Account;
        step = 1;
    }

    void Render()
    {
        Rail.Text = string.Join('\n', steps.Select((name, index) => $"{(step == index ? "›" : index < step ? "✓" : "·")} {name}"));
        Heading.Text = steps[step];
        Fields.Children.Clear();
        Feedback.Text = "";
        Back.Visibility = step is > 0 and < 7 ? Visibility.Visible : Visibility.Collapsed;
        Next.Visibility = Visibility.Visible;
        Next.Content = step switch { 6 => "_Install", 7 => "_Retry", 8 => "_Open Console", _ => "_Next" };
        Next.IsEnabled = true;
        collect = () => { };
        switch (step)
        {
            case 0:
                Description.Text = "Set up RokoRAG on this PC. You’ll need internet access, administrator approval, and an authenticator app for first sign-in.";
                break;
            case 1:
                Description.Text = "Setup checks this PC before installing. If Windows needs an update, save your work in other Windows Linux apps before continuing.";
                CheckPc();
                AddButton("Check _again", CheckPc);
                break;
            case 2:
                Description.Text = "RokoRAG keeps its index and database in this location. You can choose another local drive.";
                var path = TextField("_Storage folder", storage);
                var advanced = new Expander { Header = "Advanced" };
                var tuning = new StackPanel(); advanced.Content = tuning; Fields.Children.Add(advanced);
                var ram = TextField("_Memory (MiB)", memory.ToString(), tuning);
                var cpu = TextField("_Processors (optional)", cpus?.ToString() ?? "", tuning);
                collect = () =>
                {
                    var candidate = path.Text.Trim();
                    if (!Path.IsPathFullyQualified(candidate) || candidate.StartsWith(@"\\")) throw new InvalidOperationException("Choose an absolute folder on a local drive.");
                    if (!uint.TryParse(ram.Text, out memory) || memory < 4096 || memory > 65536) throw new InvalidOperationException("Enter memory between 4096 and 65536 MiB.");
                    if (cpu.Text.Length > 0 && (!uint.TryParse(cpu.Text, out var count) || count < 1 || count > Environment.ProcessorCount))
                        throw new InvalidOperationException("Enter no more processors than this PC has.");
                    cpus = cpu.Text.Length == 0 ? null : uint.Parse(cpu.Text);
                    var drive = new DriveInfo(Path.GetPathRoot(candidate)!);
                    if (drive.DriveType != DriveType.Fixed || drive.AvailableFreeSpace < DiskEstimate())
                        throw new InvalidOperationException($"Choose a local drive with at least {DiskEstimate() / (1L << 30)} GiB free.");
                    storage = candidate;
                };
                Description.Text += $" Allow about {DiskEstimate() / (1L << 30)} GiB for setup and storage.";
                path.IsReadOnly = File.Exists(SetupInstallation.ProfilePath);
                ram.IsReadOnly = cpu.IsReadOnly = !SetupInstallation.CanTuneDraft();
                break;
            case 3:
                Description.Text = "Native uses a Windows account to read folders and check permissions. Choose an account that can read the folders you want to index. Setup uses its password only to register the Windows service.";
                var user = TextField("Windows _account", account);
                if (SetupInstallation.HasNative)
                {
                    user.IsReadOnly = true;
                    Description.Text = "Native is already installed. RokoRAG will use the existing Windows file access account.";
                }
                else
                {
                    var password = PasswordField("Windows account _password");
                    var create = new CheckBox { Content = "Create this local account if it doesn’t exist", IsChecked = createLocalAccount };
                    Fields.Children.Add(create);
                    collect = () =>
                    {
                        account = user.Text.Trim();
                        nativeSecret = password.Password.Length == 0 ? nativeSecret : password.Password;
                        createLocalAccount = create.IsChecked == true;
                        if (!account.Contains('\\') || string.IsNullOrEmpty(nativeSecret)) throw new InvalidOperationException("Enter a Windows account and its password. Use .\\name for a local account.");
                        password.Clear();
                    };
                }
                break;
            case 4:
                Description.Text = "Setup will generate a certificate. Enter the hostname or IPv4 address you’ll use to open the Console on this PC.";
                var host = TextField("_Hostname or IP address", address);
                var binding = TextField("HTTPS _port", port.ToString());
                if (File.Exists(SetupInstallation.ProfilePath)) { host.IsReadOnly = true; binding.IsReadOnly = true; }
                collect = () =>
                {
                    address = host.Text.Trim().ToLowerInvariant();
                    SetupInstallation.ValidateAddress(address);
                    if (!int.TryParse(binding.Text, out port) || port is < 1 or > 65535 or 8082 or 8443) throw new InvalidOperationException("Choose a free HTTPS port, such as 443 or 9443.");
                    if (!SetupInstallation.IsRunning()) Installation.CheckPort(port);
                };
                break;
            case 5:
                Description.Text = "Choose the first Console administrator. Use a temporary password of at least 14 characters. On first sign-in, RokoRAG prompts you to change it and set up your authenticator.";
                var admin = TextField("_Username", administrator);
                var mail = TextField("_Email address", email);
                var secret = PasswordField("_Temporary password");
                var confirm = PasswordField("C_onfirm password");
                collect = () =>
                {
                    administrator = admin.Text.Trim(); email = mail.Text.Trim();
                    if (!Regex.IsMatch(administrator, "^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$") || !MailAddress.TryCreate(email, out var parsed) || parsed.Address != email || !email.Contains('@'))
                        throw new InvalidOperationException("Enter a valid email address and a username of 3–64 letters, digits, dots, dashes, or underscores.");
                    if (secret.Password.Length > 0 || administratorSecret == null)
                    {
                        if (secret.Password.Length < 14 || secret.Password != confirm.Password) throw new InvalidOperationException("Enter matching passwords of at least 14 characters.");
                        administratorSecret = secret.Password;
                    }
                    secret.Clear(); confirm.Clear();
                };
                break;
            case 6:
                Description.Text = $"Review the installation.\n\nStorage: {storage}\nFile access account: {account}\nConsole: {new UriBuilder("https", address, port).Uri}\nCertificate: generated on this PC";
                var startup = new CheckBox { Content = "Start RokoRAG when I sign in to Windows", IsChecked = atSignIn };
                Fields.Children.Add(startup);
                collect = () => atSignIn = startup.IsChecked == true;
                break;
            case 7:
                Description.Text = "Setup will keep completed work so you can retry an interrupted installation.";
                Fields.Children.Add(new ProgressBar { IsIndeterminate = busy, Height = 7 });
                break;
            case 8:
                Heading.Text = "RokoRAG is ready";
                Description.Text = "Open the verified Console address, sign in, and add the first folder you want to search. Use RokoRAG Control to reopen the Console or stop the application.";
                break;
        }
    }

    long DiskEstimate()
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(SetupInstallation.Source, "release-manifest.json")))!;
        var archive = (string?)manifest["imageArchive"]?["path"];
        var bundled = archive == null ? 0 : new FileInfo(Path.Combine(SetupInstallation.Source, archive)).Length;
        // Allow space for temporary imports and initial index/database growth.
        return Math.Max(20L << 30, 2 * bundled + (10L << 30));
    }

    async void CheckPc()
    {
        Next.IsEnabled = false;
        Feedback.Text = "Checking Windows and WSL Containers…";
        try
        {
            if (!OperatingSystem.IsWindowsVersionAtLeast(10, 0, 26100) || RuntimeInformation.OSArchitecture != Architecture.X64)
                throw new InvalidOperationException("Install Windows 11 version 24H2 or newer before continuing.");
            bool ready = await Task.Run(SetupInstallation.WslReady);
            if (!ready && !await Task.Run(SetupInstallation.VirtualizationAvailable))
                throw new InvalidOperationException("Turn on hardware virtualization in the PC’s firmware, then check again. If this is a virtual machine, ask its administrator to enable nested virtualization.");
            Feedback.Text = ready ? "Ready: Windows and WSL Containers are available." : "Setup will take care of this: install or update WSL Containers. A Windows restart may be required.";
            Next.IsEnabled = true;
        }
        catch (Exception error) { Feedback.Text = error.Message; }
    }

    TextBox TextField(string title, string value, Panel? parent = null)
    {
        var box = new TextBox { Text = value, Margin = new Thickness(0, 0, 0, 9) };
        AddField(title, box, parent ?? Fields);
        return box;
    }

    PasswordBox PasswordField(string title)
    {
        var box = new PasswordBox { Margin = new Thickness(0, 0, 0, 9) };
        AddField(title, box, Fields);
        return box;
    }

    static void AddField(string title, Control field, Panel parent)
    {
        var label = new Label { Content = title, Target = field, Padding = new Thickness(0, 2, 0, 3) };
        AutomationProperties.SetLabeledBy(field, label);
        parent.Children.Add(label); parent.Children.Add(field);
    }

    void AddButton(string title, Action click)
    {
        var button = new Button { Content = title, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 0, 0, 7) };
        button.Click += (_, _) => click();
        Fields.Children.Add(button);
    }

    void BackClick(object sender, RoutedEventArgs e) { step--; Render(); }
    void CloseClick(object sender, RoutedEventArgs e) { if (!busy) Close(); }

    async void NextClick(object sender, RoutedEventArgs e)
    {
        try
        {
            if (control || step == 8) { await OpenConsole(); return; }
            collect();
            if (step >= 6) { await Install(); return; }
            step++; Render();
        }
        catch (Exception error) { Feedback.Text = error.Message; }
    }

    async Task Install()
    {
        if (busy) return;
        lastFailure = null;
        if (!File.Exists(SetupInstallation.ProfilePath))
        {
            if (administratorSecret == null || (!SetupInstallation.HasNative && nativeSecret == null))
                throw new InvalidOperationException("Review the File access and Administrator steps before retrying.");
            SetupInstallation.ValidateAddress(address);
            Installation.CheckPort(port);
            SetupInstallation.CreateProfile(address, port, storage, memory, cpus);
        }
        else SetupInstallation.SaveDraftResources(memory, cpus);
        SetupInstallation.SaveResume(new(account, atSignIn, createLocalAccount));
        busy = true; step = 7; Render();
        Next.IsEnabled = false; Cancel.IsEnabled = false;
        try
        {
            if (!SetupInstallation.IsRunning())
            {
                Feedback.Text = "Checking Windows components and Native…";
                using var machine = await Task.Run(() => new MachineBroker());
                if (!await Task.Run(SetupInstallation.WslReady))
                {
                    var result = await Task.Run(() => machine.Run(new { operation = "prerequisites" }));
                    if ((bool?)result["restart"] == true)
                    {
                        SetupInstallation.ResumeAtSignIn();
                        Feedback.Text = "Restart Windows to continue setup. After signing in, enter the passwords again.";
                        AddButton("_Restart now", () =>
                        {
                            Process.Start(Path.Combine(Environment.SystemDirectory, "shutdown.exe"), "/r /t 0");
                            Close();
                        });
                        return;
                    }
                    if (!await Task.Run(SetupInstallation.WslReady)) throw new InvalidOperationException("WSL Containers did not pass the version and component checks.");
                }
                Feedback.Text = "Verifying the Native file service…";
                await Task.Run(SetupInstallation.CheckSessionName);
                var inspection = await Task.Run(() => machine.Run(new { operation = "native-inspect" }));
                bool replaceNative = (bool?)inspection["update"] == true;
                if (replaceNative && MessageBox.Show(this,
                    "Setup will update and restart the existing Native file service. Its Windows account, identity, and encryption keys are kept. File access is briefly interrupted.",
                    "Update the Native file service", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes)
                    throw new InvalidOperationException("Native needs to be updated before setup can continue. Select Retry when you are ready.");
                if (replaceNative) Feedback.Text = "Updating and restarting the Native file service…";
                var status = await Task.Run(() => machine.Run(new { operation = "native", account, password = nativeSecret, createLocal = createLocalAccount, replaceNative }));
                nativeSecret = null;
                Feedback.Text = "Creating and checking the Console certificate…";
                var installation = SetupInstallation.Open();
                var certificate = await Task.Run(installation.PrepareCertificate);
                using var ca = X509CertificateLoader.LoadCertificateFromFile(certificate);
                if (!SetupInstallation.IsTrusted(ca))
                {
                    var consent = MessageBox.Show(this, $"Trust RokoRAG’s local certificate authority for your Windows account? Windows uses this authority to trust the Console certificate.\n\nConsole: {SetupInstallation.ConsoleUri()}\nThumbprint: {ca.Thumbprint}",
                        "Trust the RokoRAG certificate", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No);
                    if (consent != MessageBoxResult.Yes) throw new InvalidOperationException("The certificate is waiting for your approval. Select Retry to continue setup.");
                    SetupInstallation.Trust(ca);
                }
                var inputs = new InstallInputs { Username = administrator, Email = email, Password = administratorSecret };
                var identity = Path.Combine(installation.State, "identity", "identity.json");
                var active = (status["controllers"]?.AsArray() ?? []).FirstOrDefault(item => (bool?)item?["active"] == true);
                var saved = File.Exists(identity) ? JsonNode.Parse(File.ReadAllText(identity)) : null;
                var activeId = (string?)active?["id"];
                var savedId = (string?)saved?["controller_id"];
                if (activeId != null && savedId != null && saved?["pending"] == null && activeId != savedId)
                    throw new InvalidOperationException("This installation’s saved Native pairing no longer matches. Repair the pairing before starting the encrypted database.");
                if (saved == null || saved["pending"] != null && savedId != activeId)
                {
                    if (activeId != null && MessageBox.Show(this,
                            $"Native is connected to installation {activeId}. Replacing the connection removes that installation’s access to Native. Replace it?",
                            "Native is already paired", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) != MessageBoxResult.Yes)
                        throw new InvalidOperationException("The existing Native pairing was kept. Retry when you are ready to continue.");
                    inputs.PairingCode = (string?)((await Task.Run(() => machine.Run(new { operation = "pair", controller = activeId })))["code"]);
                }
                SetupInstallation.Start(inputs);
                administratorSecret = null;
            }
            await WaitForDeployment();
            step = 8; Render();
            Feedback.Text = SetupInstallation.CurrentStatus().Error ?? "";
        }
        catch (Exception error)
        {
            lastFailure = Feedback.Text = error.Message;
            AddButton("_Review setup choices", () => { step = 2; Render(); });
            AddButton("Save _diagnostics", SaveDiagnostics);
        }
        finally
        {
            busy = false;
            if (Fields.Children.OfType<ProgressBar>().FirstOrDefault() is { } bar)
                bar.Visibility = Visibility.Collapsed;
            Cancel.IsEnabled = true; Next.IsEnabled = true;
        }
    }

    async Task WaitForDeployment()
    {
        var deadline = DateTime.UtcNow.AddMinutes(45);
        do
        {
            var status = SetupInstallation.CurrentStatus();
            Feedback.Text = status.Stage switch
            {
                "pairing" => "Connecting RokoRAG to Native…", "images" => "Getting the RokoRAG application. This can take several minutes…",
                "database" => "Preparing the encrypted database…", "migration" => "Migrating the encrypted database…",
                "administrator" => "Verifying the Console administrator…",
                "services" => "Starting and checking application services…", "verifying" => "Checking the Console address…", _ => "Starting RokoRAG…"
            };
            if (status.Stage == "failed") throw new InvalidOperationException(status.Error);
            if (status.Stage == "ready") return;
            await Task.Delay(700);
        } while (DateTime.UtcNow < deadline);
        throw new TimeoutException("RokoRAG is still starting. Reopen Windows Setup to check its status.");
    }

    void ShowControl()
    {
        Title = "RokoRAG Control";
        Rail.Text = "RokoRAG";
        Heading.Text = "Your installation";
        Back.Visibility = Visibility.Collapsed;
        Next.Content = "_Open Console";
        Fields.Children.Clear();
        Feedback.Text = lastFailure ?? "";
        if (!File.Exists(SetupInstallation.CompletedPath))
        {
            Description.Text = "Run RokoRAG Setup before starting the application.";
            Next.IsEnabled = false;
            return;
        }
        var status = SetupInstallation.CurrentStatus();
        var installed = SetupRelease.Active;
        var incoming = SetupRelease.Incoming;
        bool matchingRelease = installed == incoming;
        Description.Text = $"{SetupInstallation.ConsoleUri()}\n\nInstalled release: {installed?.Version ?? "Earlier evaluation build"}\n{(status.Stage == "ready" ? "Running" : status.Error ?? status.Stage)}";
        Next.IsEnabled = status.Stage == "ready";
        AddButton("Refresh _status", ShowControl);
        AddButton("Save _diagnostics", SaveDiagnostics);
        if (UpgradeCoordinator.Pending is { } pending)
        {
            Heading.Text = "A RokoRAG update needs attention";
            Description.Text = $"Update from {pending.Previous.Version} to {pending.Target.Version}. Setup will finish the update or recover the previous release.";
            Feedback.Text = lastFailure ?? pending.Failure ?? "";
            Next.IsEnabled = false;
            AddButton("_Resume update", async () => await UpdateInstallation(resume: true));
            return;
        }
        if (!matchingRelease)
        {
            try
            {
                var versions = UpgradeCoordinator.CheckRelease();
                Heading.Text = "A RokoRAG update is available";
                Description.Text += $"\n\nUpdate to {versions.Target.Version}. The existing Console address, Native pairing, and indexed data are kept.";
                AddButton("_Update RokoRAG", async () => await UpdateInstallation(resume: false));
            }
            catch (InvalidOperationException error) { Feedback.Text = lastFailure ?? error.Message; }
        }
        var saved = File.Exists(SetupInstallation.ResumePath)
            ? JsonSerializer.Deserialize<SetupInstallation.ResumeState>(File.ReadAllText(SetupInstallation.ResumePath)) : null;
        if (saved != null)
        {
            var startup = new CheckBox { Content = "Start RokoRAG when I sign in to Windows", IsChecked = saved.StartAtSignIn };
            startup.Click += async (_, _) =>
            {
                startup.IsEnabled = false;
                try
                {
                    bool selected = startup.IsChecked == true;
                    await Task.Run(() => SetupInstallation.SetStartAtSignIn(selected));
                    saved = saved with { StartAtSignIn = selected };
                    SetupInstallation.SaveResume(saved);
                }
                catch (Exception error) { startup.IsChecked = saved.StartAtSignIn; Feedback.Text = error.Message; }
                finally { startup.IsEnabled = true; }
            };
            Fields.Children.Add(startup);
        }
        if (SetupInstallation.IsRunning())
        {
            AddButton("_Stop RokoRAG", () =>
            {
                if (MessageBox.Show(this, "Stop RokoRAG? Searches stop until you start it again. Your data is kept.", Title, MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) == MessageBoxResult.Yes)
                    SetupInstallation.Stop();
                ShowControl();
            });
            if (matchingRelease) AddButton("Repair the _Native file service", async () =>
            {
                try
                {
                    using var machine = await Task.Run(() => new MachineBroker());
                    await Task.Run(() => machine.Run(new { operation = "native" }));
                    Feedback.Text = "The Native file service is ready.";
                }
                catch (Exception error) { Feedback.Text = error.Message; }
            });
        }
        else
            AddButton("_Start or repair RokoRAG", async () =>
            {
                try
                {
                    if (busy) return;
                    busy = true;
                    if (matchingRelease && (SetupInstallation.CurrentStatus().Stage == "failed" || !SetupInstallation.HasNative))
                    {
                        using var machine = await Task.Run(() => new MachineBroker());
                        await Task.Run(() => machine.Run(new { operation = "native" }));
                    }
                    SetupInstallation.Start(new());
                    await WaitForDeployment(); ShowControl();
                }
                catch (Exception error) { Feedback.Text = error.Message; }
                finally { busy = false; }
            });
    }

    async Task UpdateInstallation(bool resume)
    {
        if (busy) return;
        lastFailure = null;
        try
        {
            busy = updating = true;
            if (!resume)
            {
                var versions = UpgradeCoordinator.CheckRelease();
                var gib = Math.Ceiling(await Task.Run(UpgradeCoordinator.BackupBytes) / (double)(1L << 30));
                if (MessageBox.Show(this,
                    $"Update RokoRAG from {versions.Previous.Version} to {versions.Target.Version}?\n\n" +
                    $"Setup will keep a local recovery copy of about {gib:N0} GiB, plus the Native files. Extra disk space is needed for images and recovery.\n\n" +
                    "The Console and search will be unavailable while Native, the database, and application services are updated. Existing sign-in and pairing are retained.",
                    "Update RokoRAG", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes)
                    return;
            }
            Heading.Text = resume ? "Resuming the RokoRAG update" : "Updating RokoRAG";
            Description.Text = "Keep Setup open until the update or recovery finishes.";
            Fields.Children.Clear();
            Fields.Children.Add(new ProgressBar { IsIndeterminate = true, Height = 7 });
            Feedback.Text = "Checking the installed release…";
            Cancel.IsEnabled = Next.IsEnabled = false;
            var progress = new Progress<string>(message => { if (updating) Feedback.Text = message; });
            await Task.Run(() => UpgradeCoordinator.Execute(progress));
        }
        catch (Exception error) { lastFailure = error.Message; }
        finally
        {
            updating = busy = false;
            Cancel.IsEnabled = true;
            ShowControl();
        }
    }

    async Task OpenConsole()
    {
        await SetupInstallation.CheckConsole();
        Process.Start(new ProcessStartInfo(SetupInstallation.ConsoleUri().AbsoluteUri) { UseShellExecute = true });
    }

    void SaveDiagnostics()
    {
        var dialog = new Microsoft.Win32.SaveFileDialog { FileName = "rokorag-setup-diagnostics.json", Filter = "JSON files (*.json)|*.json" };
        if (dialog.ShowDialog(this) != true) return;
        try
        {
            var data = new { WindowsBuild = Environment.OSVersion.Version.Build, NativeInstalled = SetupInstallation.HasNative,
                Status = SetupInstallation.CurrentStatus(), SetupScreen = Heading.Text, Error = lastFailure,
                Update = UpgradeCoordinator.Pending };
            File.WriteAllText(dialog.FileName, JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true }));
            Feedback.Text = (lastFailure is null ? "" : lastFailure + "\n\n") + "Diagnostics saved.";
        }
        catch (IOException error) { Feedback.Text = error.Message; }
        catch (UnauthorizedAccessException error) { Feedback.Text = error.Message; }
    }
}
