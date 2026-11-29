using System.Diagnostics;
using System.ComponentModel;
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
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Threading;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

public partial class SetupWindow : Window
{
    readonly string[] steps = ["Welcome", "Check this PC", "Storage", "File access", "Secure address", "Administrator", "Review", "Install", "Finish"];
    readonly bool control;
    readonly bool reviewSettings;
    int step;
    string storage = SetupInstallation.DefaultStorage;
    string account = SetupInstallation.NativeServiceAccount ?? SetupInstallation.Account;
    string address = "";
    int port;
    SetupInstallation.Resources draftResources = new(8192, null, "", "");
    string administrator = "", email = "";
    string? nativeSecret, administratorSecret;
    bool atSignIn, createLocalAccount, busy;
    bool advanced;
    bool useGeneratedCertificate;
    CertificateInput? suppliedCertificate;
    string? certificateSummary;
    bool updating;
    string? lastFailure;
    string? imagePreflightDetails;
    object? updateReview;
    SetupInstallation.Resources? updateResources;
    Action? reviewBack;
    Action collect = () => { };
    Action? cancelDecision;
    Func<Task>? primaryAction;
    (SetupInstallation.Status Status, bool Locked, bool NeedsSetup, bool NeedsSettings)? displayedControl;

    public SetupWindow(bool showControl, bool openUpdateReview = false, bool reviewSettings = false)
    {
        InitializeComponent();
        control = showControl;
        this.reviewSettings = reviewSettings;
        PreviewKeyDown += (_, args) =>
        {
            if (args.Key != Key.Escape) return;
            if (cancelDecision == null && (control || !Cancel.IsEnabled ||
                (primaryAction == null && Grid.GetColumn(Cancel) != 0))) return;
            args.Handled = true;
            if (cancelDecision != null) cancelDecision();
            else Close();
        };
        Closing += async (_, args) =>
        {
            if (cancelDecision != null)
            {
                args.Cancel = true;
                cancelDecision();
                return;
            }
            if (busy && (updating || !SetupInstallation.IsRunning()))
            {
                args.Cancel = true;
                Feedback.Text = "Wait for the current Windows setup operation to finish before closing.";
                return;
            }
            updateReview = null;
            if (control || !MaintenanceStop.Pending || UpgradeCoordinator.Pending != null || AdvancedConfiguration.Pending) return;
            args.Cancel = true;
            Back.IsEnabled = Next.IsEnabled = Cancel.IsEnabled = false;
            if (await RestoreInstallerStop()) await Dispatcher.InvokeAsync(Close);
            else ShowInstalledSetup();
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
                if (control)
                {
                    ShowControl();
                    var refresh = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
                    refresh.Tick += (_, _) =>
                    {
                        if (busy || cancelDecision != null || !File.Exists(SetupInstallation.CompletedPath)) return;
                        try { if (ControlState() != displayedControl) ShowControl(); }
                        catch (Exception error) { Feedback.Text = error.Message; }
                    };
                    refresh.Start();
                    Closed += (_, _) => refresh.Stop();
                    return;
                }
                if (File.Exists(SetupInstallation.CompletedPath)) { ShowInstalledSetup(openUpdateReview); return; }
                await Task.Run(() => { address = SetupInstallation.SuggestAddress(); port = SetupInstallation.SuggestPort(); });
                Restore();
                Render();
            }
            catch (Exception error) { Feedback.Text = error.Message; }
        };
    }

    // Swap the content within the existing window. The original controls and
    // inputs stay alive while a decision or validation is pending.
    async Task<bool> Decide(string title, string description, string action, FrameworkElement? content = null,
        Func<Task>? validate = null)
    {
        var result = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        var previousFocus = Keyboard.FocusedElement as UIElement;
        bool validating = false;
        void CancelPrompt() { if (!validating) result.TrySetResult(false); }
        void CancelClick(object sender, RoutedEventArgs args) => CancelPrompt();
        async void AcceptClick(object sender, RoutedEventArgs args)
        {
            if (validating || result.Task.IsCompleted) return;
            if (validate == null) { result.TrySetResult(true); return; }
            DecisionAccept.IsEnabled = DecisionCancel.IsEnabled = DecisionContent.IsEnabled = false;
            DecisionFeedback.Text = "Checking the certificate…";
            validating = true;
            try { await validate(); result.TrySetResult(true); }
            catch (Exception error) { DecisionFeedback.Text = error.Message; }
            finally
            {
                validating = false;
                DecisionAccept.IsEnabled = DecisionCancel.IsEnabled = DecisionContent.IsEnabled = true;
            }
        }
        void FocusDecision(object? sender, EventArgs args)
        {
            if (DecisionPage.IsVisible && !DecisionPage.IsKeyboardFocusWithin) DecisionCancel.Focus();
        }

        DecisionTitle.Text = title;
        DecisionDescription.Text = description;
        DecisionContent.Content = content;
        DecisionFeedback.Text = "";
        DecisionAccept.Content = action;
        DecisionAccept.Click += AcceptClick;
        DecisionCancel.Click += CancelClick;
        cancelDecision = CancelPrompt;
        Activated += FocusDecision;
        bool wasDefault = Next.IsDefault;
        Next.IsDefault = false;
        WizardPage.Visibility = Visibility.Collapsed;
        DecisionPage.Visibility = Visibility.Visible;
        DecisionScroll.ScrollToTop();
        if (IsActive) DecisionCancel.Focus();
        else SetupAttention.Request(new WindowInteropHelper(this).Handle);
        try { return await result.Task; }
        finally
        {
            Activated -= FocusDecision;
            cancelDecision = null;
            DecisionAccept.Click -= AcceptClick;
            DecisionCancel.Click -= CancelClick;
            DecisionContent.Content = null;
            DecisionPage.Visibility = Visibility.Collapsed;
            WizardPage.Visibility = Visibility.Visible;
            Next.IsDefault = wasDefault;
            if (IsActive && previousFocus?.IsVisible == true) previousFocus.Focus();
        }
    }

    async Task<MachineBroker> RequestWindowsApproval(string reason)
    {
        if (!IsActive && !await Decide("Administrator approval is needed",
            $"Windows will ask for administrator approval to {reason}.", "_Continue"))
            throw new OperationCanceledException("Setup was canceled before requesting administrator approval.");
        while (true)
        {
            Feedback.Text = $"Windows will ask for administrator approval to {reason}.";
            await Dispatcher.Yield(DispatcherPriority.Background);
            try { return await Task.Run(() => new MachineBroker()); }
            catch (Win32Exception error) when (error.NativeErrorCode == 1223)
            {
                if (!await Decide("Administrator approval is needed",
                    $"Windows did not grant approval to {reason}.", "_Retry"))
                    throw new OperationCanceledException("Setup was canceled before Windows granted administrator approval.", error);
            }
        }
    }

    void Restore()
    {
        if (!File.Exists(SetupInstallation.ProfilePath)) return;
        var saved = JsonNode.Parse(File.ReadAllText(SetupInstallation.ProfilePath))!;
        address = (string)saved["ingress"]!["hostname"]!;
        port = (int)saved["ingress"]!["port"]!;
        storage = (string)saved["wsl_containers"]!["storage_path"]!;
        draftResources = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(SetupInstallation.ProfilePath));
        advanced = (string?)saved["ingress"]!["mode"] == "manual";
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
        primaryAction = null;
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
                var simple = new RadioButton { Content = "_Simple — guided setup with generated HTTPS", IsChecked = !advanced };
                var custom = new RadioButton { Content = "_Advanced — configure resources and HTTPS", IsChecked = advanced };
                Fields.Children.Add(simple);
                Fields.Children.Add(custom);
                collect = () =>
                {
                    advanced = custom.IsChecked == true;
                    if (!advanced) { suppliedCertificate = null; certificateSummary = null; useGeneratedCertificate = true; }
                };
                break;
            case 1:
                Description.Text = "Setup checks this PC before installing. If Windows needs an update, save your work in other Windows Linux apps before continuing.";
                CheckPc();
                AddButton("Check _again", CheckPc);
                break;
            case 2:
                Description.Text = "RokoRAG keeps its index and database in this location. You can choose another local drive.";
                var path = TextField("_Storage folder", storage);
                var tuningOptions = new Expander { Header = "Advanced", IsExpanded = advanced };
                var tuning = new StackPanel(); tuningOptions.Content = tuning; Fields.Children.Add(tuningOptions);
                var readResources = ResourceFields(tuning, draftResources, SetupInstallation.CanTuneDraft());
                collect = () =>
                {
                    var candidate = path.Text.Trim();
                    if (!Path.IsPathFullyQualified(candidate) || candidate.StartsWith(@"\\")) throw new InvalidOperationException("Choose an absolute folder on a local drive.");
                    draftResources = readResources();
                    var drive = new DriveInfo(Path.GetPathRoot(candidate)!);
                    if (drive.DriveType != DriveType.Fixed || drive.AvailableFreeSpace < DiskEstimate())
                        throw new InvalidOperationException($"Choose a local drive with at least {DiskEstimate() / (1L << 30)} GiB free.");
                    storage = candidate;
                };
                Description.Text += $" Allow about {DiskEstimate() / (1L << 30)} GiB for setup and storage.";
                path.IsReadOnly = File.Exists(SetupInstallation.ProfilePath);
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
                Description.Text = advanced
                    ? "Choose the Console address. You can generate a certificate or import one that covers this address."
                    : "Setup will generate a certificate. Enter the hostname or IPv4 address you’ll use to open the Console on this PC.";
                var host = TextField("_Hostname or IP address", address);
                var binding = TextField("HTTPS _port", port.ToString());
                if (File.Exists(SetupInstallation.ProfilePath)) { host.IsReadOnly = true; binding.IsReadOnly = true; }
                collect = () =>
                {
                    address = host.Text.Trim().ToLowerInvariant();
                    SetupInstallation.ValidateAddress(address);
                    if (!int.TryParse(binding.Text, out port) || port is < 1 or > 65535 or 8082 or 8443) throw new InvalidOperationException("Choose a free HTTPS port, such as 443 or 9443.");
                    if (!SetupInstallation.IsRunning()) Installation.CheckPort(port);
                    if (suppliedCertificate != null)
                        AdvancedConfiguration.ValidateCertificate(address, suppliedCertificate, SetupInstallation.Source);
                };
                if (advanced)
                {
                    var status = new TextBlock { Text = certificateSummary ?? "", TextWrapping = TextWrapping.Wrap };
                    Fields.Children.Add(status);
                    AddButton("_Provide a certificate…", async () =>
                    {
                        try
                        {
                            var hostname = host.Text.Trim().ToLowerInvariant();
                            SetupInstallation.ValidateAddress(hostname);
                            var result = await ReadCertificate(hostname, SetupInstallation.Source);
                            if (result is not { } certificate) return;
                            suppliedCertificate = certificate.Input;
                            useGeneratedCertificate = false;
                            status.Text = certificateSummary = CertificateSummary(certificate.Info);
                            Feedback.Text = "";
                        }
                        catch (Exception error) { Feedback.Text = error.Message; }
                    });
                    AddButton("Use _generated HTTPS", () =>
                    {
                        suppliedCertificate = null;
                        useGeneratedCertificate = true;
                        status.Text = certificateSummary = "";
                    });
                }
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
                bool imported = suppliedCertificate != null || (!useGeneratedCertificate && File.Exists(SetupInstallation.ProfilePath)
                    && (string?)DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["ingress"]?["mode"] == "manual");
                Description.Text = $"Review the installation.\n\nStorage: {storage}\nFile access account: {account}\nConsole: {new UriBuilder("https", address, port).Uri}\nCertificate: {(imported ? "provided by you" : "generated on this PC")}";
                var startup = new CheckBox { Content = "Start RokoRAG when I sign in to Windows", IsChecked = atSignIn };
                Fields.Children.Add(startup);
                collect = () => atSignIn = startup.IsChecked == true;
                break;
            case 7:
                Description.Text = "Setup will keep completed work so you can retry an interrupted installation.";
                Fields.Children.Add(new ProgressBar { IsIndeterminate = busy, Height = 7 });
                break;
            case 8:
                AddConsoleLink();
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

    Func<SetupInstallation.Resources> ResourceFields(Panel panel, SetupInstallation.Resources saved, bool editable)
    {
        TextBox NumberField(string label, string value, int digits)
        {
            var box = TextField(label, value, panel);
            box.MaxLength = digits;
            box.Width = (box.MaxLength + 2) * box.FontSize;
            box.HorizontalAlignment = HorizontalAlignment.Left;
            box.IsReadOnly = !editable;
            box.AllowDrop = false;
            InputMethod.SetIsInputMethodEnabled(box, false);
            bool Fits(string input) => input.All(char.IsAsciiDigit) &&
                box.Text.Length - box.SelectionLength + input.Length <= box.MaxLength;
            box.PreviewTextInput += (_, e) => e.Handled = !Fits(e.Text);
            DataObject.AddPastingHandler(box, (_, e) =>
            {
                if (e.DataObject.GetData(DataFormats.UnicodeText) is string input && Fits(input))
                    e.FormatToApply = DataFormats.UnicodeText;
                else
                    e.CancelCommand();
            });
            return box;
        }
        uint memoryLimit = SetupInstallation.SystemMemoryLimitMiB();
        string memoryLabel = memoryLimit == 0 ? "_Memory (no RAM remains after the Windows and VM reserves)" :
            $"_Memory (MiB, maximum {memoryLimit:N0} on this PC)";
        var ram = NumberField(memoryLabel, saved.Memory.ToString(), memoryLimit.ToString().Length);
        var cpu = NumberField($"WSL _processors (1–{Environment.ProcessorCount}, blank for WSL default)",
            saved.Cpus?.ToString() ?? "", Environment.ProcessorCount.ToString().Length);
        var adapters = NvidiaAdapters();
        ComboBox Processor(string label, string savedGpu)
        {
            var choices = new ComboBox { IsEnabled = editable, Margin = new Thickness(0, 0, 0, 9) };
            choices.Items.Add(new ComboBoxItem { Content = "CPU (no GPU)", Tag = "" });
            choices.SelectedIndex = 0;
            foreach (var (uuid, name) in adapters)
            {
                var item = new ComboBoxItem { Content = name, Tag = uuid };
                choices.Items.Add(item);
                if (string.Equals(savedGpu, uuid, StringComparison.OrdinalIgnoreCase)) choices.SelectedItem = item;
            }
            if (savedGpu.Length > 0 && choices.SelectedIndex == 0)
            {
                var missing = new ComboBoxItem { Content = $"Saved GPU (not detected): {savedGpu}", Tag = savedGpu };
                choices.Items.Add(missing);
                choices.SelectedItem = missing;
            }
            AddField(label, choices, panel);
            return choices;
        }
        ComboBox Count(string label, int min, int max, int selected)
        {
            var box = new ComboBox { ItemsSource = Enumerable.Range(min, max - min + 1),
                Width = 64, HorizontalAlignment = HorizontalAlignment.Left,
                SelectedItem = selected, IsEnabled = editable, Margin = new Thickness(0, 0, 0, 6) };
            AddField(label, box, panel);
            return box;
        }
        var pipelines = Count("File _pipelines", 4, 64, saved.Pipelines);
        var docling = Processor("_Docling device", saved.DoclingGpu);
        var parsing = Count("Concurrent parsing _conversions", 1, saved.Pipelines, saved.Parsing);
        var embed = Processor("_FastEmbed device", saved.FastEmbedGpu);
        var embedding = Count("Concurrent _embedding requests", 1, saved.Pipelines, saved.Embedding);
        var summary = new TextBlock { TextWrapping = TextWrapping.Wrap };
        panel.Children.Add(summary);
        static string Layout(string service, int total)
        {
            // The deployment renderer uses uniform replicas of up to four workers.
            int workers = Enumerable.Range(1, 4).Last(n => total % n == 0);
            return $"{service}: {total / workers} replicas × {workers} workers = {total} processors.";
        }
        void RefreshSummary()
        {
            if (parsing.SelectedItem is int p && embedding.SelectedItem is int e)
                summary.Text = Layout("Docling", p) + "\n" + Layout("FastEmbed", e);
        }
        pipelines.SelectionChanged += (_, _) =>
        {
            int limit = (int)pipelines.SelectedItem;
            foreach (var box in new[] { parsing, embedding })
            {
                int selected = (int)box.SelectedItem;
                box.ItemsSource = Enumerable.Range(1, limit);
                box.SelectedItem = Math.Min(limit, selected);
            }
        };
        parsing.SelectionChanged += (_, _) => RefreshSummary();
        embedding.SelectionChanged += (_, _) => RefreshSummary();
        RefreshSummary();
        return () =>
        {
            if (!editable) return saved;
            if (memoryLimit == 0)
                throw new InvalidOperationException("This PC has no WSL memory available after reserving RAM for Windows and virtualization.");
            if (!uint.TryParse(ram.Text, out var mb) || mb == 0 || mb > memoryLimit)
                throw new InvalidOperationException($"Enter a whole number from 1 to {memoryLimit:N0} MiB.");
            uint? processors = null;
            if (!string.IsNullOrWhiteSpace(cpu.Text))
            {
                if (!uint.TryParse(cpu.Text, out var count) || count < 1 || count > Environment.ProcessorCount)
                    throw new InvalidOperationException($"Enter between 1 and {Environment.ProcessorCount} processors, or leave the field blank.");
                processors = count;
            }
            return new(mb, processors, (string)((ComboBoxItem)docling.SelectedItem).Tag, (string)((ComboBoxItem)embed.SelectedItem).Tag,
                (int)pipelines.SelectedItem, (int)parsing.SelectedItem, (int)embedding.SelectedItem);
        };
    }

    static Dictionary<string, string> NvidiaAdapters()
    {
        var adapters = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var executable = Path.Combine(Environment.SystemDirectory, "nvidia-smi.exe");
        if (!File.Exists(executable)) return adapters;
        try
        {
            using var process = Process.Start(new ProcessStartInfo(executable, "--query-gpu=index,uuid,name --format=csv,noheader")
                { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true });
            if (process == null) return adapters;
            var output = process.StandardOutput.ReadToEndAsync();
            // Keep CPU setup available when the display driver stops responding.
            if (!process.WaitForExit(2000)) { process.Kill(); return adapters; }
            if (process.ExitCode != 0) return adapters;
            foreach (var line in output.GetAwaiter().GetResult().Split('\n'))
            {
                var fields = line.Split(',', 3, StringSplitOptions.TrimEntries);
                if (fields.Length == 3 && fields[1].StartsWith("GPU-", StringComparison.Ordinal) &&
                    Guid.TryParseExact(fields[1][4..], "D", out _))
                    adapters[fields[1]] = $"GPU {fields[0]} — {fields[2]}";
            }
        }
        catch (Win32Exception) { /* A missing or unavailable driver leaves CPU available. */ }
        catch (InvalidOperationException) { /* The driver utility exited during timeout handling. */ }
        return adapters;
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

    void AddButton(string title, Action click, Panel? parent = null)
    {
        var button = new Button { Content = title, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 0, 0, 7) };
        button.Click += (_, _) => { if (!busy) click(); };
        (parent ?? Fields).Children.Add(button);
    }

    void BackClick(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        if (reviewBack != null) { reviewBack(); return; }
        if (updateReview != null) { ShowInstalledSetup(); return; }
        step--;
        Render();
    }
    void CloseClick(object sender, RoutedEventArgs e) { if (!busy) Close(); }

    async void NextClick(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        try
        {
            if (primaryAction != null) { await primaryAction(); return; }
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
            SetupInstallation.CreateProfile(address, port, storage, draftResources);
        }
        else SetupInstallation.SaveDraftResources(draftResources);
        SetupInstallation.SaveResume(new(account, atSignIn, createLocalAccount));
        busy = true; step = 7; Render();
        Next.IsEnabled = false; Cancel.IsEnabled = false;
        try
        {
            if (!SetupInstallation.IsRunning())
            {
                if (suppliedCertificate is { } selection)
                {
                    Feedback.Text = "Checking the supplied HTTPS certificate…";
                    var revision = await Task.Run(() => AdvancedConfiguration.StageCertificate(selection, SetupInstallation.Source));
                    AdvancedConfiguration.SaveDraftCertificate(revision);
                    suppliedCertificate = null;
                }
                else if (useGeneratedCertificate &&
                         (string?)DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["ingress"]?["mode"] == "manual")
                    AdvancedConfiguration.SaveDraftCertificate(Guid.NewGuid().ToString("N"), generated: true);
                bool wslReady = await Task.Run(SetupInstallation.WslReady);
                using var machine = await RequestWindowsApproval(wslReady ? "check and configure the Native file service" :
                    "install or update WSL Containers and configure the Native file service");
                if (!wslReady)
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
                if (replaceNative && !await Decide("Update the Native file service?",
                    "Setup will update and restart the service. It keeps the Windows account, service identity, and encryption keys. File access is briefly interrupted.", "_Update Native"))
                    throw new InvalidOperationException("Native needs to be updated before setup can continue. Select Retry when you are ready.");
                if (replaceNative) Feedback.Text = "Updating and restarting the Native file service…";
                var status = await Task.Run(() => machine.Run(new { operation = "native", account, password = nativeSecret, createLocal = createLocalAccount, replaceNative }));
                nativeSecret = null;
                Feedback.Text = "Creating and checking the Console certificate…";
                var installation = SetupInstallation.Open();
                var certificate = await Task.Run(installation.PrepareCertificate);
                await ApproveCertificateTrust(certificate);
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
                    if (activeId != null && !await Decide("Replace the existing Native pairing?",
                            $"Native is connected to installation {activeId}. Replacing the connection removes that installation’s access to Native.",
                            "_Replace pairing"))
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

    async Task ApproveCertificateTrust(string? path)
    {
        if (path == null) return;
        var authorities = new X509Certificate2Collection();
        authorities.ImportFromPemFile(path);
        try
        {
            var untrusted = authorities.Cast<X509Certificate2>().Where(certificate => !SetupInstallation.IsTrusted(certificate)).ToArray();
            foreach (var certificate in untrusted)
            {
                if (certificate.Extensions.OfType<X509BasicConstraintsExtension>().FirstOrDefault()?.CertificateAuthority != true)
                    throw new InvalidDataException("The private trust bundle must contain CA certificates.");
                if (!await Decide("Trust this certificate authority?",
                    $"Trust {certificate.Subject} for connections made by your Windows account.\n\nThumbprint: {certificate.Thumbprint}",
                    "_Trust certificate"))
                    throw new InvalidOperationException("The certificate is waiting for your approval.");
            }
            foreach (var certificate in untrusted) SetupInstallation.Trust(certificate);
        }
        finally
        {
            foreach (var certificate in authorities) certificate.Dispose();
        }
    }

    static string CertificateSummary(JsonObject info) =>
        $"Certificate validated. Expires {DateTimeOffset.Parse((string)info["expires"]!):d}.";

    async Task<(CertificateInput Input, JsonObject Info)?> ReadCertificate(string hostname, string payload)
    {
        var fields = new CertificateFields(this);
        (CertificateInput, JsonObject)? selection = null;
        try
        {
            bool accepted = await Decide("Provide an HTTPS certificate",
                $"Choose a certificate that covers {hostname}.", "_Validate certificate", fields, async () =>
                {
                    var input = fields.Read();
                    var info = await Task.Run(() => AdvancedConfiguration.ValidateCertificate(hostname, input, payload));
                    selection = (input, info);
                });
            return accepted ? selection : null;
        }
        finally { fields.ClearPassword(); }
    }

    async Task ChangeCertificate(SetupRelease release, bool generated = false)
    {
        if (busy) return;
        bool refresh = false;
        try
        {
            busy = updating = true;
            var origin = SetupInstallation.ConsoleUri();
            var selection = generated ? null : await ReadCertificate(origin.Host, release.Payload);
            if (!generated && selection == null) return;
            var preview = selection is { } certificate ? CertificateSummary(certificate.Info) :
                "Setup will generate a new local certificate. Other devices will need to trust its new certificate authority.";
            if (!await Decide("Apply the HTTPS certificate?",
                $"{preview}\n\nRokoRAG will restart to use this certificate for {origin}.", "_Apply certificate"))
                return;
            using var operation = LockControl();
            if (SetupRelease.Active != release)
                throw new InvalidOperationException("The active release changed. Refresh Control before applying settings.");
            var revision = await Task.Run(() => AdvancedConfiguration.StageCertificate(selection?.Input, release.Payload));
            await ApproveCertificateTrust(AdvancedConfiguration.CertificateTrustPath(revision));
            Feedback.Text = "Restarting RokoRAG with the new certificate…";
            Next.IsEnabled = false;
            await Task.Run(() => AdvancedConfiguration.Apply(revision, generated, release));
            lastFailure = null;
            refresh = true;
        }
        catch (Exception error) { lastFailure = Feedback.Text = error.Message; refresh = !Next.IsEnabled; }
        finally { busy = updating = false; if (refresh) ShowControl(); }
    }

    void ShowInstalledSetup(bool openReview = false)
    {
        PresentUpdatePage();
        if (UpgradeCoordinator.Pending is { } pending)
        {
            Heading.Text = "A RokoRAG update needs attention";
            Description.Text = $"Update from {pending.Previous.Version} to {pending.Target.Version}. Setup will finish the update or recover the previous release.";
            Feedback.Text = lastFailure ?? pending.Failure ?? "";
            SetSetupAction("_Resume update", () => UpdateInstallation(resume: true));
        }
        else if (AdvancedConfiguration.Pending)
        {
            Heading.Text = "Setup settings need recovery";
            Description.Text = "Open RokoRAG Control and recover the previous settings before updating.";
        }
        else if (SetupRelease.Active == SetupRelease.Incoming)
        {
            if (reviewSettings)
            {
                var release = SetupRelease.Incoming;
                Heading.Text = "Advanced setup";
                Description.Text = $"Review the resources for RokoRAG {release.Version}. Applying settings will start RokoRAG with your selections.";
                var read = InstalledResourceFields();
                SetSetupAction("_Apply settings", async () =>
                {
                    var resources = read();
                    busy = updating = true;
                    Heading.Text = "Applying settings";
                    Description.Text = "Keep Setup open while RokoRAG restarts and checks its services.";
                    var (progress, timer) = ShowProgress("Checking the installed settings…");
                    try
                    {
                        await Task.Run(() => AdvancedConfiguration.ApplyResources(resources, release, progress));
                        ShowSetupCompletion("Setup is complete", $"RokoRAG {release.Version} is ready with your resource settings.");
                    }
                    catch (Exception error)
                    {
                        ShowInstalledSetup();
                        Feedback.Text = error.Message;
                    }
                    finally
                    {
                        busy = updating = false;
                        timer.Stop();
                    }
                });
                return;
            }
            ShowSetupCompletion("Setup is complete", $"RokoRAG {SetupRelease.Incoming.Version} is installed. Open RokoRAG Control from the Start menu to manage it.");
            return;
        }
        else
        {
            try
            {
                var versions = UpgradeCoordinator.CheckRelease();
                if (lastFailure != null)
                {
                    Heading.Text = "Update did not finish";
                    Description.Text = $"RokoRAG {versions.Previous.Version} is still the active release.\n\n{lastFailure}";
                    Feedback.Text = "";
                    AddButton("Save _diagnostics", SaveDiagnostics);
                    SetSetupAction("_Retry update", () => UpdateInstallation(resume: false, reviewed: versions, resources: updateResources));
                    return;
                }
                if (openReview) { _ = ConfigureUpdate(versions); return; }
                Heading.Text = "A RokoRAG update is available";
                Description.Text = $"Installed version: {versions.Previous.Version}\nNew version: {versions.Target.Version}\n\n" +
                    "Windows setup files are installed. The update keeps your Console address, Native pairing, and indexed data.";
                if (MaintenanceStop.Pending)
                    Description.Text += "\n\nSetup stopped RokoRAG for maintenance. Canceling restarts the installed release.";
                else if (SetupInstallation.IsRunning())
                    Description.Text += "\n\nSetup will stop RokoRAG, apply the update, and restart it.";
                SetSetupAction("_Next", () => ConfigureUpdate(versions));
            }
            catch (InvalidOperationException error)
            {
                Heading.Text = "This update is unavailable";
                Description.Text = "Open the installer for the installed release or its supported update.";
                Feedback.Text = lastFailure ?? error.Message;
            }
        }
        if (!string.IsNullOrEmpty(Feedback.Text)) AddButton("Save _diagnostics", SaveDiagnostics);
    }

    Task ConfigureUpdate((SetupRelease Previous, SetupRelease Target) versions)
    {
        if (!reviewSettings) return ReviewUpdate(versions, null);
        PresentUpdatePage();
        Heading.Text = "Advanced settings";
        Description.Text = "Choose the resources to use after the update.";
        updateResources ??= SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(SetupInstallation.ProfilePath));
        var read = ResourceFields(Fields, updateResources, editable: true);
        SetSetupAction("_Next", () =>
        {
            updateResources = read();
            return ReviewUpdate(versions, updateResources);
        });
        return Task.CompletedTask;
    }

    async Task ReviewUpdate((SetupRelease Previous, SetupRelease Target) versions, SetupInstallation.Resources? resources)
    {
        PresentUpdatePage();
        // Each visit has its own estimate so a late result can't enable an
        // action on a different visit after Back or Cancel.
        var review = updateReview = new object();
        Heading.Text = "Review update";
        Description.Text = $"Update from {versions.Previous.Version} to {versions.Target.Version}.";
        Back.IsEnabled = true;
        Back.Visibility = Visibility.Visible;
        if (resources != null) reviewBack = () => _ = ConfigureUpdate(versions);
        SetSetupAction("_Install update", () => UpdateInstallation(resume: false, reviewed: versions, resources: resources));
        Next.IsEnabled = false;
        Feedback.Text = "Estimating the space needed for recovery…";
        Back.Focus();
        try
        {
            if (SetupInstallation.IsRunning())
                Description.Text += "\n\nThe Console and search will be unavailable while Setup updates RokoRAG.";
            else
            {
                Description.Text = $"RokoRAG {versions.Previous.Version} is stopped. Choose Install update to update to {versions.Target.Version}";
                Description.Text += MaintenanceStop.Matches(versions.Previous.Id)
                    ? $", or Cancel to restart {versions.Previous.Version}." : ".";
            }
            Description.Text += "\n\nYour existing sign-in, Native pairing, and indexed data will be kept.";
            if (resources != null)
            {
                var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
                Description.Text += $"\n\nConsole address: {SetupInstallation.ConsoleUri()}\nStorage: {profile.Storage}";
                Description.Text += $"\n\nMemory: {resources.Memory} MiB\nWSL processors: {resources.Cpus?.ToString() ?? "WSL default"}" +
                    $"\nFile pipelines: {resources.Pipelines}\nDocling: {resources.Parsing} concurrent conversions · {Device(resources.DoclingGpu)}" +
                    $"\nFastEmbed: {resources.Embedding} concurrent requests · {Device(resources.FastEmbedGpu)}";
                static string Device(string gpu) => gpu.Length == 0 ? "CPU" : gpu;
            }
            var gib = Math.Ceiling(await Task.Run(UpgradeCoordinator.BackupBytes) / (double)(1L << 30));
            if (updateReview != review) return;
            Description.Text += $"\n\nSetup will keep a local recovery copy of about {gib:N0} GiB, plus the Native files. Extra disk space is needed for images and recovery.";
            Feedback.Text = "";
            Next.IsEnabled = true;
        }
        catch (Exception error)
        {
            if (updateReview == review)
                Feedback.Text = $"Setup couldn't prepare the update review. Go back to try again.\n\n{error.Message}";
        }
    }

    Func<SetupInstallation.Resources> InstalledResourceFields(DeploymentProfile? profile = null)
    {
        profile ??= DeploymentProfile.Read(SetupInstallation.ProfilePath);
        return ResourceFields(Fields, SetupInstallation.Resources.FromProfile(profile), editable: true);
    }

    void ShowSetupCompletion(string heading, string description)
    {
        PresentInstalledPage("RokoRAG Setup", "RokoRAG Setup");
        Heading.Text = heading;
        Description.Text = description;
        AddConsoleLink();
        SetSetupAction("_Finish", () => { Close(); return Task.CompletedTask; });
        Cancel.Visibility = Visibility.Collapsed;
    }

    void AddConsoleLink()
    {
        if (ConsoleLink.ReadyAddress() is not Uri uri) return;
        var line = new TextBlock { TextWrapping = TextWrapping.Wrap };
        line.Inlines.Add("Console  ");
        var link = new Hyperlink(new Run(uri.AbsoluteUri)) { NavigateUri = uri, Focusable = true };
        link.Click += (_, _) =>
        {
            if (ConsoleLink.Open(uri) is string error) Feedback.Text = error;
        };
        line.Inlines.Add(link);
        Fields.Children.Add(line);
    }

    void PresentUpdatePage()
    {
        PresentInstalledPage("RokoRAG Setup", "RokoRAG Setup");
        Cancel.Content = "_Cancel";
    }

    void PresentInstalledPage(string title, string rail)
    {
        updateReview = null;
        reviewBack = null;
        Title = title;
        Rail.Text = rail;
        Back.Visibility = Visibility.Collapsed;
        Fields.Children.Clear();
        Feedback.Text = lastFailure ?? "";
        Next.Visibility = Visibility.Collapsed;
        Next.IsEnabled = false;
        Next.ClearValue(Control.BackgroundProperty);
        Next.ClearValue(Control.ForegroundProperty);
        Cancel.Visibility = Visibility.Visible;
        Cancel.Content = "_Close";
        Cancel.IsEnabled = true;
        primaryAction = null;
    }

    void SetSetupAction(string title, Func<Task> action)
    {
        primaryAction = action;
        Next.Content = title;
        Next.IsEnabled = true;
        Next.Visibility = Visibility.Visible;
        Next.SetResourceReference(Control.BackgroundProperty, SystemColors.HighlightBrushKey);
        Next.SetResourceReference(Control.ForegroundProperty, SystemColors.HighlightTextBrushKey);
    }

    static (SetupInstallation.Status Status, bool Locked, bool NeedsSetup, bool NeedsSettings) ControlState() =>
        (SetupInstallation.CurrentStatus(), MaintenanceStop.OperationInProgress(),
            UpgradeCoordinator.Pending != null || (MaintenanceStop.Pending && !AdvancedConfiguration.Pending), AdvancedConfiguration.Pending);

    static FileStream LockControl()
    {
        FileStream operation;
        try { operation = MaintenanceStop.UpdateLock(); }
        catch (IOException error) when ((error.HResult & 0xffff) is 32 or 33)
        {
            throw new InvalidOperationException("RokoRAG maintenance is in progress. Try again when it finishes.", error);
        }
        try
        {
            if (UpgradeCoordinator.Pending == null && !MaintenanceStop.Pending && !AdvancedConfiguration.Pending) return operation;
            throw new InvalidOperationException("Finish the previous setup or recovery operation before changing this installation.");
        }
        catch { operation.Dispose(); throw; }
    }

    async Task HandOffToSetup()
    {
        busy = true;
        try
        {
            if (!SetupWindowSession.ActivateExisting(control: false, returnToControl: true))
            {
                Feedback.Text = "Opening RokoRAG Setup…";
                using var setup = Process.Start(new ProcessStartInfo(MaintenanceStop.Launcher, "--from-control") { UseShellExecute = false });
                if (setup == null) throw new IOException("Windows could not open RokoRAG Setup.");
                // Keep Control available if Setup cannot publish a ready window.
                var deadline = Stopwatch.StartNew();
                while (!SetupWindowSession.ActivateExisting(control: false, returnToControl: true))
                {
                    if (deadline.Elapsed >= TimeSpan.FromSeconds(10)) throw new IOException("Setup did not open. Try opening it again.");
                    await Task.Delay(100);
                }
            }
            busy = false;
            Close();
        }
        catch (Exception error) { lastFailure = Feedback.Text = error.Message; }
        finally { busy = false; }
    }

    void ShowControl()
    {
        PresentInstalledPage("RokoRAG Control", "RokoRAG");
        Heading.Text = "Your installation";
        Next.Content = "_Open Console";
        Next.Visibility = Visibility.Visible;
        if (!File.Exists(SetupInstallation.CompletedPath))
        {
            Description.Text = "Finish setting up RokoRAG before starting the application.";
            Next.IsEnabled = false;
            AddButton("Open RokoRAG _Setup", async () => await HandOffToSetup());
            return;
        }
        var state = ControlState();
        displayedControl = state;
        var status = state.Status;
        var installed = SetupRelease.Active;
        var incoming = SetupRelease.Incoming;
        bool matchingRelease = installed == incoming;
        string statusText = status.Stage switch
        {
            "ready" => "Running",
            "stopped" => "Stopped. Start RokoRAG to open the Console.",
            "stopping" => "Stopping RokoRAG. The Console is unavailable.",
            "failed" => "RokoRAG could not start. The Console is unavailable.",
            _ => "Starting RokoRAG. The Console will be available when it is ready."
        };
        Description.Text = $"{SetupInstallation.ConsoleUri()}\n\nInstalled version: {installed?.Version ?? "Earlier evaluation build"}\n{statusText}";
        if (status.Error != null && lastFailure == null) Feedback.Text = status.Error;
        Next.IsEnabled = status.Stage == "ready";
        void AddStatusActions()
        {
            AddButton("Refresh _status", ShowControl);
            AddButton("Save _diagnostics", SaveDiagnostics);
        }
        if (state.Locked)
        {
            Heading.Text = "Maintenance is in progress";
            Description.Text = "Setup or another Control window is working. Console access and administrative actions will return when maintenance is finished.";
            Next.IsEnabled = false;
            AddStatusActions();
            return;
        }
        if (state.NeedsSetup)
        {
            Heading.Text = "Setup needs attention";
            Description.Text = "Open RokoRAG Setup to continue the update or recover the installed release.";
            Next.IsEnabled = false;
            AddButton("Open RokoRAG _Setup", async () => await HandOffToSetup());
            AddStatusActions();
            return;
        }
        if (state.NeedsSettings && installed != null)
        {
            Heading.Text = "Restore previous setup settings";
            Next.IsEnabled = false;
            AddButton("_Recover settings", async () =>
            {
                if (busy) return;
                busy = updating = true;
                try { await Task.Run(() => AdvancedConfiguration.Recover(installed)); lastFailure = null; }
                catch (Exception error) { lastFailure = error.Message; }
                finally { busy = updating = false; ShowControl(); }
            });
            AddStatusActions();
            return;
        }
        if (!matchingRelease)
        {
            try
            {
                var target = UpgradeCoordinator.CheckRelease().Target;
                Description.Text += $"\n\nUpdate available: {target.Version}";
                AddButton("Open _Setup", async () => await HandOffToSetup());
                Fields.Children.Add(new TextBlock { Text = "Administration", FontWeight = FontWeights.SemiBold,
                    Margin = new Thickness(0, 12, 0, 8) });
            }
            catch (InvalidOperationException) { /* This installed package is not an applicable update. */ }
        }
        AddStatusActions();
        if (matchingRelease && installed != null)
        {
            var advancedSettings = new Expander { Header = "Advanced settings" };
            var settings = new StackPanel();
            advancedSettings.Content = settings;
            Fields.Children.Add(advancedSettings);
            AddButton("_Provide an HTTPS certificate…", async () => await ChangeCertificate(installed), settings);
            AddButton("_Generate a new evaluation certificate…", async () => await ChangeCertificate(installed, generated: true), settings);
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
                    using var operation = LockControl();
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
            AddButton("_Stop RokoRAG", async () =>
            {
                if (!await Decide("Stop RokoRAG?", "Searches stop until you start RokoRAG again. Your data is kept.", "_Stop now")) return;
                busy = updating = true;
                Next.IsEnabled = false;
                Feedback.Text = "Stopping RokoRAG…";
                try { using var operation = LockControl(); await Task.Run(MaintenanceStop.Stop); lastFailure = null; }
                catch (Exception error) { lastFailure = error.Message; }
                finally { busy = updating = false; ShowControl(); }
            });
            if (matchingRelease) AddButton("Repair the _Native file service", async () =>
            {
                try
                {
                    busy = updating = true;
                    using var operation = LockControl();
                    using var machine = await RequestWindowsApproval("repair the Native file service");
                    await Task.Run(() => machine.Run(new { operation = "native" }));
                    Feedback.Text = "The Native file service is ready.";
                }
                catch (Exception error) { Feedback.Text = error.Message; }
                finally { busy = updating = false; }
            });
        }
        else
            AddButton("_Start or repair RokoRAG", async () =>
            {
                try
                {
                    if (busy) return;
                    busy = true;
                    using var operation = LockControl();
                    if (matchingRelease && (SetupInstallation.CurrentStatus().Stage == "failed" || !SetupInstallation.HasNative))
                    {
                        using var machine = await RequestWindowsApproval("repair the Native file service");
                        await Task.Run(() => machine.Run(new { operation = "native" }));
                    }
                    SetupInstallation.Start(new());
                    await WaitForDeployment(); ShowControl();
                }
                catch (Exception error) { Feedback.Text = error.Message; }
                finally { busy = false; }
            });
    }

    async Task<bool> RestoreInstallerStop()
    {
        busy = updating = true;
        Feedback.Text = "Restarting the installed release…";
        try
        {
            await Task.Run(() =>
            {
                using var operation = MaintenanceStop.UpdateLock();
                if (UpgradeCoordinator.Pending == null) MaintenanceStop.Restore();
            });
            return !MaintenanceStop.Pending;
        }
        catch (Exception error)
        {
            lastFailure = string.IsNullOrEmpty(lastFailure) ? error.Message : lastFailure + "\n\n" + error.Message;
            return false;
        }
        finally { busy = updating = false; }
    }

    (IProgress<string>, DispatcherTimer) ShowProgress(string initialActivity)
    {
        WizardScroll.ScrollToTop();
        Fields.Children.Clear();
        Fields.Children.Add(new ProgressBar { IsIndeterminate = true, Height = 7 });
        Feedback.Text = "";
        var line = new DockPanel { Margin = new Thickness(0, 12, 0, 0) };
        var elapsed = new TextBlock { Margin = new Thickness(8, 0, 0, 0) };
        DockPanel.SetDock(elapsed, Dock.Right);
        line.Children.Add(elapsed);
        var detail = new TextBlock { Text = initialActivity, TextWrapping = TextWrapping.Wrap };
        line.Children.Add(detail);
        Fields.Children.Add(line);
        var clock = Stopwatch.StartNew();
        void ShowElapsed() => elapsed.Text = $"{(int)clock.Elapsed.TotalMinutes}:{clock.Elapsed.Seconds:00} elapsed";
        var timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
        timer.Tick += (_, _) => ShowElapsed();
        ShowElapsed();
        timer.Start();
        Back.IsEnabled = Cancel.IsEnabled = Next.IsEnabled = false;
        var progress = new Progress<string>(message =>
        {
            if (!timer.IsEnabled || detail.Text == message) return;
            detail.Text = message;
            detail.ToolTip = message;
            clock.Restart();
            ShowElapsed();
        });
        return (progress, timer);
    }

    async Task UpdateInstallation(bool resume, (SetupRelease Previous, SetupRelease Target)? reviewed = null,
        SetupInstallation.Resources? resources = null)
    {
        if (busy) return;
        SetupRelease? finishedTarget = null;
        try
        {
            busy = updating = true;
            SetupRelease target;
            if (!resume)
            {
                var versions = UpgradeCoordinator.CheckRelease();
                if (versions != reviewed)
                    throw new InvalidOperationException("The active installation changed. Review the update again.");
                target = versions.Target;
            }
            else target = UpgradeCoordinator.Pending?.Target ?? throw new InvalidOperationException("There is no interrupted update to resume.");
            updateReview = null;
            lastFailure = imagePreflightDetails = null;
            Heading.Text = resume ? "Resuming the RokoRAG update" : "Updating RokoRAG";
            Description.Text = "Keep Setup open until the update or recovery finishes.";
            var (progress, timer) = ShowProgress("Checking the installed release…");
            try
            {
                await Task.Run(() => UpgradeCoordinator.Execute(progress, reason =>
                    Dispatcher.InvokeAsync(() => RequestWindowsApproval(reason)).Task.Unwrap().GetAwaiter().GetResult(), resources));
            }
            finally { timer.Stop(); }
            finishedTarget = target;
        }
        catch (Exception error)
        {
            lastFailure = error.Message;
            imagePreflightDetails = error is ImagePreflightException ? error.InnerException?.ToString() : null;
        }
        finally
        {
            if (MaintenanceStop.Pending && UpgradeCoordinator.Pending == null) await RestoreInstallerStop();
            updating = busy = false;
            if (finishedTarget == null || lastFailure != null) ShowInstalledSetup();
            else if (SetupRelease.Active == finishedTarget)
                ShowSetupCompletion("Update complete", $"RokoRAG {finishedTarget.Version} is running. Open RokoRAG Control from the Start menu to manage it.");
            else
                ShowSetupCompletion("The previous release was restored", $"RokoRAG {SetupRelease.Active?.Version} is running. You can reopen Setup to retry the update.");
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
                ImagePreflightDetails = imagePreflightDetails,
                Update = UpgradeCoordinator.Pending };
            File.WriteAllText(dialog.FileName, JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true }));
            Feedback.Text = (lastFailure is null ? "" : lastFailure + "\n\n") + "Diagnostics saved.";
        }
        catch (IOException error) { Feedback.Text = error.Message; }
        catch (UnauthorizedAccessException error) { Feedback.Text = error.Message; }
    }
}
