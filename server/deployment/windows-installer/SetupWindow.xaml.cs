using System.Diagnostics;
using System.ComponentModel;
using System.IO;
using System.Net.Mail;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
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
    SetupInstallation.Resources draftResources = null!;
    InstallationSpace diskSpace = null!;
    string administrator = "", email = "", instanceName = "";
    string? nativeSecret, administratorSecret;
    bool atSignIn, createLocalAccount, busy;
    bool advanced;
    bool useGeneratedCertificate;
    CertificateInput? suppliedCertificate;
    AcmeSettings? acmeSelection;
    string? certificateSummary;
    bool updating, editingInstalledSettings;
    string? lastFailure;
    readonly string? launchingBundle = Environment.GetEnvironmentVariable("ROKORAG_SETUP_BUNDLE_DIAGNOSTIC");
    readonly List<(DateTimeOffset Time, string Operation)> installSteps = new();
    Exception? installError;
    readonly bool openedWithProfile = File.Exists(SetupInstallation.ProfilePath);
    readonly bool openedWithResume = File.Exists(SetupInstallation.ResumePath);
    string openingRoute = "Welcome";
    SetupInstallation.Opening? attemptOpening;
    SetupInstallation.Opening CurrentOpening => new(openingRoute, openedWithProfile, openedWithResume);
    string? imagePreflightDetails;
    object? updateReview;
    UpgradeCoordinator.UpdateReview? reviewedUpdate;
    UpgradeCoordinator.DriveBudget[]? updateSpace;
    SetupInstallation.Resources? updateResources;
    Action? reviewBack;
    Action collect = () => { };
    Action? cancelDecision;
    Func<Task>? primaryAction;
    (SetupInstallation.Status Status, bool Locked, bool NeedsSetup, bool NeedsSettings)? displayedControl;

    bool resumeBackupSelection;
    string? verifiedRestartMode;

    void OpenHelp(object sender, RoutedEventArgs e) => OpenHelpTopic("index");

    void OpenHelpTopic(string topic)
    {
        try
        {
            string directory = control ? SetupRelease.Active?.DirectoryPath ?? AppContext.BaseDirectory : AppContext.BaseDirectory;
            string file = Path.Combine(directory, "help", topic + ".html");
            if (!File.Exists(file)) throw new FileNotFoundException("This release does not include a Windows operator guide.");
            Process.Start(new ProcessStartInfo(file) { UseShellExecute = true });
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or Win32Exception)
        {
            MessageBox.Show(this, error.Message, "RokoRAG Help", MessageBoxButton.OK, MessageBoxImage.Information);
        }
    }

    public SetupWindow(bool showControl, bool openUpdateReview = false, bool reviewSettings = false, string? prerequisiteResume = null)
    {
        Environment.SetEnvironmentVariable("ROKORAG_SETUP_BUNDLE_DIAGNOSTIC", null);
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
        Closed += (_, _) => migrationTimer?.Stop();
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
            if (control || editingInstalledSettings || !MaintenanceStop.Pending || UpgradeCoordinator.HasJournal || AdvancedConfiguration.Pending) return;
            args.Cancel = true;
            Back.IsEnabled = Next.IsEnabled = Cancel.IsEnabled = false;
            if (await RestoreInstallerStop()) await Dispatcher.InvokeAsync(Close);
            else ShowInstalledSetup();
        };
        Loaded += async (_, _) =>
        {
            try
            {
                if (control)
                {
                    openingRoute = "Control requested";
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
                if (File.Exists(SetupInstallation.CompletedPath) || UpgradeCoordinator.Pending != null)
                {
                    openingRoute = UpgradeCoordinator.Pending != null ? "Interrupted recovery or update" :
                        openUpdateReview ? "Update review requested for completed install" : "Completed installation";
                    ShowInstalledSetup(openUpdateReview); return;
                }
                // Closing the wizard does not complete Windows servicing. Handle
                // a relaunch before probing the network, profile, storage or WSL.
                if (TryShowPendingRestart(Microsoft.Win32.Registry.CurrentUser)) return;
                // A resume switch selects a page. Only a new boot proves a restart.
                prerequisiteResume = verifiedRestartMode ?? prerequisiteResume;
                await Task.Run(() => { address = SetupInstallation.SuggestAddress(); port = SetupInstallation.SuggestPort(); });
                Restore();
                if (prerequisiteResume != null)
                {
                    step = 1;
                    advanced = prerequisiteResume == "--resume-prerequisites-advanced";
                    resumeBackupSelection = prerequisiteResume == "--resume-prerequisites-restore";
                    useGeneratedCertificate = !advanced && !File.Exists(SetupInstallation.ProfilePath);
                    openingRoute = "Resuming the Windows prerequisite check";
                }
                Render();
            }
            catch (Exception error) { Feedback.Text = error.Message; }
        };
    }

    // Swap the content within the existing window. The original controls and
    // inputs stay alive while a decision or validation is pending.
    async Task<bool> Decide(string title, string description, string action, FrameworkElement? content = null,
        Func<Task>? validate = null, string cancelLabel = "_Cancel")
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
        DecisionCancel.Content = cancelLabel;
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
        var resume = File.Exists(SetupInstallation.ResumePath)
            ? JsonSerializer.Deserialize<SetupInstallation.ResumeState>(File.ReadAllText(SetupInstallation.ResumePath)) : null;
        instanceName = resume?.InstanceName ?? "";
        if (!File.Exists(SetupInstallation.ProfilePath))
        {
            var host = WindowsHost.Read();
            draftResources = new(host.DefaultMemoryMiB, host.DefaultCpus, "", "",
                Parsing: host.DefaultConcurrency, Embedding: host.DefaultConcurrency);
            // Prefer the ordinary database minimum before offering evaluation mode.
            long required = draftResources.Budget.ReserveMiB + 2048;
            if (required > host.MaximumMemoryMiB)
                draftResources = draftResources with { Parsing = 1, Embedding = 1 };
            draftResources = draftResources with { Memory = (uint)Math.Min(host.MaximumMemoryMiB,
                Math.Max(host.DefaultMemoryMiB, draftResources.Budget.ReserveMiB + 2048)) };
            return;
        }
        var saved = JsonNode.Parse(File.ReadAllText(SetupInstallation.ProfilePath))!;
        address = (string)saved["ingress"]!["hostname"]!;
        port = (int)saved["ingress"]!["port"]!;
        storage = (string)saved["wsl_containers"]!["storage_path"]!;
        draftResources = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(SetupInstallation.ProfilePath));
        openingRoute = "Welcome with saved profile";
        advanced = (string?)saved["ingress"]!["mode"] is "manual" or "acme";
        if (resume == null) return;
        attemptOpening = resume.Opening;
        atSignIn = resume.StartAtSignIn;
        createLocalAccount = resume.CreateLocalAccount;
        if (!SetupInstallation.HasNative) account = resume.Account;
        step = 1;
        openingRoute = "Check this PC with saved profile and resume record";
    }

    string ResourceSummary() => $"{draftResources.Memory:N0} MiB WSL memory, " +
        (draftResources.SelectedPostgresMiB == 0 ? "PostgreSQL budget requires review, " : $"{draftResources.SelectedPostgresMiB} MiB PostgreSQL, ") +
        $"{draftResources.EmbeddingMiB} MiB budgeted for embedding, " +
        $"{draftResources.Cpus?.ToString() ?? "default"} WSL processors, {draftResources.Pipelines} file pipelines, " +
        $"{draftResources.Parsing} concurrent parsing, {draftResources.Embedding} concurrent embedding.";

    internal static string PcReadiness(WindowsHost host, SetupInstallation.Resources resources)
    {
        string memory = resources.Memory % 1024 == 0 ? $"{resources.Memory / 1024:N0} GiB" : $"{resources.Memory:N0} MiB";
        string processors = resources.Cpus switch { null => ". Processor count uses the WSL default.", 1 => " and 1 processor.", var count => $" and {count} processors." };
        return $"Windows and WSL Containers are ready.\n\nWindows has {host.MemoryBytes / (double)(1L << 30):0.#} GiB of RAM and " +
            $"{host.Processors} logical processors. Windows currently has {host.AvailableBytes / (double)(1L << 30):0.#} GiB of RAM available." +
            $"\n\nWSL Containers is configured to use {memory} of RAM{processors}\n\nAllow 16 GiB or more of Windows RAM depending on index size.";
    }

    void RenderPageHeader()
    {
        ShowActivity("");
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
    }

    void Render()
    {
        RenderPageHeader();
        switch (step)
        {
            case 0:
                Description.Text = "Set up RokoRAG on this PC. You’ll need internet access, administrator approval, and an authenticator app for first sign-in.";
                var simple = new RadioButton { Content = "_Simple — guided setup with generated HTTPS", IsChecked = !advanced };
                var custom = new RadioButton { Content = "_Advanced — configure resources and HTTPS", IsChecked = advanced };
                Fields.Children.Add(simple);
                Fields.Children.Add(custom);
                AddButton("_Restore from backup…", async () => await ReviewBackup());
                AddButton("Backup and restore help", () => OpenHelpTopic("restore"));
                collect = () =>
                {
                    if (!File.Exists(SetupInstallation.ProfilePath)) { replacementInput = null; resumeBackupSelection = false; BackupReview.ClearReplacement(); }
                    advanced = custom.IsChecked == true;
                    if (!advanced) { suppliedCertificate = null; acmeSelection = null; certificateSummary = null; useGeneratedCertificate = !File.Exists(SetupInstallation.ProfilePath); }
                };
                break;
            case 1:
                Description.Text = "Setup checks Windows and WSL Containers before configuration. Save any work in other Windows Linux apps before approving a WSL update.";
                CheckPc();
                break;
            case 2:
                Description.Text = "RokoRAG keeps its index and database in this location. You can choose another local drive.";
                var path = TextField("_Storage folder", storage);
                if (replacementInput.HasValue) AddButton("_Choose another backup…", () =>
                {
                    if (SelectRecoveryFiles() is { } media) replacementInput = media;
                });
                var pathError = new TextBlock { Foreground = Brushes.Firebrick, TextWrapping = TextWrapping.Wrap };
                Fields.Children.Add(pathError);
                var tuningOptions = new Expander { Header = "Advanced", IsExpanded = advanced || openedWithProfile };
                var tuning = new StackPanel(); tuningOptions.Content = tuning; Fields.Children.Add(tuningOptions);
                string doclingDevice = draftResources.DoclingGpu, embedDevice = draftResources.FastEmbedGpu;
                bool installAudio = draftResources.InstallAudio;
                bool ValidateStorage(bool resourcesValid)
                {
                    string? message = diskSpace.StorageError(path.Text.Trim(), doclingDevice, embedDevice, installAudio);
                    pathError.Text = message ?? "";
                    pathError.Visibility = message == null ? Visibility.Collapsed : Visibility.Visible;
                    AutomationProperties.SetHelpText(path, pathError.Text);
                    if (message == null) path.ClearValue(Control.ForegroundProperty);
                    else path.Foreground = Brushes.Firebrick;
                    Next.IsEnabled = message == null && resourcesValid;
                    return message == null;
                }
                var resources = ResourceFields(tuning, draftResources, SetupInstallation.CanTuneDraft(), tuningOptions,
                    valid => ValidateStorage(valid), (docling, embed, audio, valid) =>
                    {
                        doclingDevice = docling;
                        embedDevice = embed;
                        installAudio = audio;
                        ValidateStorage(valid);
                    }, audioPanel: Fields);
                path.TextChanged += (_, _) => ValidateStorage(resources.IsValid());
                ValidateStorage(resources.IsValid());
                collect = () =>
                {
                    if (!ValidateStorage(resources.IsValid())) { path.Focus(); throw new FieldValidationException(); }
                    draftResources = resources.Read();
                    storage = path.Text.Trim();
                };
                Description.Text += " Setup checks free space on the Windows staging drive and the selected storage drive.";
                path.IsReadOnly = !SetupInstallation.CanTuneDraft();
                if (path.IsReadOnly) Description.Text += " Storage and resource settings are locked because the deployment is running or its storage has already been created.";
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
                    // Fresh Windows profiles use Personal mode. Respect an existing deployment's identity choice.
                    if (!File.Exists(SetupInstallation.ProfilePath) ||
                        (string?)DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["settings"]?["MCP_IDENTITY_MODE"] == "native_single_user")
                        Description.Text += " For single-identity access, consider a dedicated service account if a personal account might become unavailable.";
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
                    ? "Choose the Console address. Generate a certificate, import one, or use Let's Encrypt with Cloudflare DNS."
                    : "Setup will generate a certificate. Enter the hostname or IPv4 address you’ll use to open the Console on this PC.";
                var host = TextField("_Hostname or IP address", address);
                var binding = TextField("HTTPS _port", port.ToString());
                if (File.Exists(SetupInstallation.ProfilePath)) { host.IsReadOnly = true; binding.IsReadOnly = true; }
                collect = () =>
                {
                    address = host.Text.Trim().ToLowerInvariant();
                    SetupInstallation.ValidateAddress(address);
                    if (acmeSelection != null && acmeSelection.Hostname != address)
                        throw new InvalidOperationException("Select Let's Encrypt again for the updated hostname.");
                    if (!int.TryParse(binding.Text, out port) || port is < 1 or > 65535 or 8082 or 8443) throw new InvalidOperationException("Choose a free HTTPS port, such as 443 or 9443.");
                    if (!SetupInstallation.IsRunning()) Installation.CheckPort(port);
                    if (suppliedCertificate != null)
                        AdvancedConfiguration.ValidateCertificate(address, suppliedCertificate, SetupInstallation.Source);
                };
                if (advanced) ShowCertificateOptions(host);
                break;
            case 5:
                if (BackupReview.PendingReplacement != null)
                {
                    Description.Text = "Use the administrator account and sign-in method from the backup after recovery.";
                    break;
                }
                Description.Text = "Choose the first Console administrator. Use a temporary password of at least 14 characters. On first sign-in, RokoRAG prompts you to change it and set up your authenticator.";
                var nameField = TextField("What name should identify this RokoRAG _instance? (example: RokoRAG vm1)", instanceName);
                var admin = TextField("_Username", administrator);
                var mail = TextField("_Email address", email);
                var secret = PasswordField("_Temporary password");
                var confirm = PasswordField("C_onfirm password");
                collect = () =>
                {
                    instanceName = nameField.Text.Trim();
                    if (instanceName.Length == 0 || instanceName.Contains(':'))
                        throw new InvalidOperationException("Enter an instance name without a colon.");
                    administrator = admin.Text.Trim(); email = mail.Text.Trim();
                    if (!Regex.IsMatch(administrator, "^[a-zA-Z0-9][a-zA-Z0-9._-]{2,63}$") || !MailAddress.TryCreate(email, out var parsed) || parsed.Address != email || !email.Contains('@'))
                        throw new InvalidOperationException("Enter a valid email address and a username of 3–64 letters, digits, dots, dashes, or underscores.");
                    if (secret.Password.Length > 0 || administratorSecret == null)
                    {
                        if (secret.Password.Length < 14 || secret.Password != confirm.Password) throw new InvalidOperationException("Enter matching passwords of at least 14 characters.");
                        administratorSecret = secret.Password;
                    }
                    SetupInstallation.SaveResume(new(account, atSignIn, createLocalAccount, attemptOpening, instanceName));
                    secret.Clear(); confirm.Clear();
                };
                break;
            case 6:
                if (BackupReview.PendingReplacement != null) Next.Content = "_Restore";
                Description.Text = $"Review the installation.\n\nStorage: {storage}\nFile access account: {account}\nConsole: {new UriBuilder("https", address, port).Uri}\nCertificate: {SelectedHttps(address).Description}";
                Description.Text += $"\nWSL memory: {draftResources.Memory:N0} MiB\nWSL processors: {draftResources.Cpus?.ToString() ?? "WSL default"}" +
                    $"\nFile pipelines: {draftResources.Pipelines}\nConcurrent parses: {draftResources.Parsing}\nConcurrent embeddings: {draftResources.Embedding}" +
                    $"\nInstall audio transcription: {(draftResources.InstallAudio ? "Yes" : "No")}";
                if (BackupReview.PendingReplacement is { } backup) Description.Text += $"\nRestore backup from {backup["created_at"]}, installation {backup["installation_id"]}.";
                var startup = new CheckBox { Content = "Start RokoRAG when I sign in to Windows", IsChecked = atSignIn };
                Fields.Children.Add(startup);
                collect = () => atSignIn = startup.IsChecked == true;
                break;
            case 7:
                Description.Text = "Setup will keep completed work so you can retry an interrupted installation.";
                Description.Text += "\n\nResource settings: " + ResourceSummary();
                Fields.Children.Add(new ProgressBar { IsIndeterminate = busy, Height = 7 });
                break;
            case 8:
                AddConsoleLink();
                AddButton("_Copy diagnostics", CopyDiagnostics);
                AddButton("Save _diagnostics", SaveDiagnostics);
                Heading.Text = "RokoRAG is ready";
                Description.Text = "Open the verified Console address, sign in, and add the first folder you want to search. Use RokoRAG Control to reopen the Console or stop the application.";
                break;
        }
    }


    async void CheckPc()
    {
        if (busy) return;
        busy = true;
        Next.IsEnabled = Back.IsEnabled = Cancel.IsEnabled = false;
        Fields.Children.Clear();
        installSteps.Clear();
        installError = null;
        lastFailure = null;
        var (progress, timer) = ShowProgress("Checking Windows and WSL Containers");
        var progressPanel = Fields.Children[0];
        var diagnostics = new Button { Content = "Save _diagnostics", HorizontalAlignment = HorizontalAlignment.Left };
        diagnostics.Click += (_, _) => SaveDiagnostics();
        Fields.Children.Add(diagnostics);
        if (SetupInstallation.CurrentStatus().Readiness != null) AddButton("_Copy previous startup diagnostics", CopyDiagnostics);
        void Report(string operation)
        {
            installSteps.Add((DateTimeOffset.UtcNow, operation));
            Feedback.Text = "";
            progress.Report(operation + "…");
        }
        Report("Checking the Windows installation media");
        try
        {
            var host = WindowsHost.Check();
            Report("Checking release media and available disk space");
            diskSpace = await Task.Run(() => InstallationSpace.Estimate(draftResources));
            diskSpace.CheckStaging();
            string? DriveError(string path) => diskSpace.StorageError(path, draftResources.DoclingGpu, draftResources.FastEmbedGpu, draftResources.InstallAudio);
            if (DriveError(storage) is string error &&
                (!SetupInstallation.CanTuneDraft() || !DriveInfo.GetDrives().Any(d => d.DriveType == DriveType.Fixed && DriveError(d.Name) == null)))
                throw new IOException(error);
            Report("Checking Windows and WSL Containers");
            if (await Task.Run(SetupInstallation.WslProblem) is string initialProblem)
            {
                installSteps.Add((DateTimeOffset.UtcNow, initialProblem));
                Report("Requesting Windows approval to update WSL Containers");
                using var machine = await RequestWindowsApproval("install or update WSL Containers");
                Report("Installing or updating WSL Containers prerequisites");
                var result = await Task.Run(() => machine.Run(new { operation = "prerequisites", reportProgress = true,
                        resumingPrerequisites = verifiedRestartMode != null },
                    message => Dispatcher.Invoke(() => Report(message))));
                if ((bool?)result["restart"] == true)
                {
                    var reason = (string?)result["reason"] ?? "Windows reported that a prerequisite needs a restart.";
                    ShowRestart(reason, Microsoft.Win32.Registry.CurrentUser);
                    return;
                }
                Report("Verifying WSL Containers after the update");
                if (await Task.Run(SetupInstallation.WslProblem) is string problem)
                    throw new InvalidOperationException(problem);
            }
            if (verifiedRestartMode != null)
            {
                SetupInstallation.CompleteRestart(Microsoft.Win32.Registry.CurrentUser);
                verifiedRestartMode = null;
            }
            host = WindowsHost.Check();
            Feedback.Text = PcReadiness(host, draftResources);
            if (host.AvailableBytes < ((ulong)draftResources.Memory << 20))
            {
                Feedback.Text += $"\n\nAvailable Windows RAM is below the {draftResources.Memory:N0} MiB WSL allocation. Close other apps if startup is slow.";
                AddButton("Check _again", CheckPc);
            }
            Next.IsEnabled = true;
        }
        catch (Exception error)
        {
            installError = error;
            lastFailure = Feedback.Text = $"{installSteps[^1].Operation} failed. {error.Message}";
            AddButton("Check _again", CheckPc);
        }
        finally
        {
            timer.Stop();
            Fields.Children.Remove(progressPanel);
            if (installError == null) Fields.Children.Remove(diagnostics);
            busy = false;
            Back.IsEnabled = Cancel.IsEnabled = true;
        }
    }

    sealed class FieldValidationException : Exception { }

    const string ManualRestart = "You can restart Windows manually. Save your work, choose Start → Power → Restart, " +
        "then sign back in with the same account. If Setup does not reopen, launch RokoRAG Setup again.";

    internal bool TryShowPendingRestart(Microsoft.Win32.RegistryKey user)
    {
        var (mode, rebooted) = SetupInstallation.RestartStatus(user);
        verifiedRestartMode = rebooted ? mode : null;
        if (mode == null || rebooted) return false;
        openingRoute = "Waiting for Windows to restart";
        step = 1;
        advanced = mode == "--resume-prerequisites-advanced";
        resumeBackupSelection = mode == "--resume-prerequisites-restore";
        RenderPageHeader();
        ShowRestart("Windows still needs to restart to finish setting up WSL Containers.", user);
        return true;
    }

    internal void ShowRestart(string reason, Microsoft.Win32.RegistryKey user)
    {
        // Do not offer navigation into the configuration pages until the
        // next boot. A pending-restart launch has no initialized draft yet.
        Heading.Text = "Restart Windows to continue";
        Description.Text = reason + " Closing and reopening Setup will not finish this step.";
        Back.Visibility = Visibility.Collapsed;
        Next.IsEnabled = false;
        try
        {
            SetupInstallation.ResumeAtSignIn(user, advanced, replacementInput.HasValue || resumeBackupSelection);
            Feedback.Text = "Save your work. Choose Restart now or use Start → Power → Restart. " +
                "Windows may ask for administrator approval. Setup will reopen when you sign back in.";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.Security.SecurityException)
        {
            // A policy blocking RunOnce must not strand the user in the prerequisite check.
            Feedback.Text = $"Setup could not schedule automatic resume. {ManualRestart}";
        }
        AddRestartButton(() => RequestRestart(RunRestartCommand));
    }

    internal static async Task RequestRestart(Func<ProcessStartInfo, Task> run)
    {
        // Restart only this PC, with no countdown or forced closure of unsaved work.
        string shutdown = Path.Combine(Environment.SystemDirectory, "shutdown.exe");
        const string arguments = "/r /t 0";
        try
        {
            await run(new ProcessStartInfo(shutdown, arguments)
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true
            });
        }
        // ERROR_ACCESS_DENIED and ERROR_PRIVILEGE_NOT_HELD can occur on launch
        // or as shutdown.exe's exit code. Elevate only this fixed command once.
        catch (Win32Exception error) when (error.NativeErrorCode is 5 or 1314)
        {
            await run(new ProcessStartInfo(shutdown, arguments)
            {
                UseShellExecute = true, Verb = "runas", WindowStyle = ProcessWindowStyle.Hidden
            });
        }
    }

    internal static async Task RunRestartCommand(ProcessStartInfo command)
    {
        using var process = Process.Start(command) ?? throw new IOException("Windows could not start the restart command.");
        if (command.UseShellExecute)
        {
            // Shell elevation does not support redirecting the child process streams.
            await process.WaitForExitAsync();
            if (process.ExitCode != 0) throw new Win32Exception(process.ExitCode);
            return;
        }
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        await Task.WhenAll(output, error, process.WaitForExitAsync());
        if (process.ExitCode == 0) return;
        string diagnostic = string.Join(" ", new[] { error.Result.Trim(), output.Result.Trim() }.Where(s => s.Length != 0));
        throw new Win32Exception(process.ExitCode, $"Windows exit code {process.ExitCode}. {diagnostic}".TrimEnd());
    }

    internal Button AddRestartButton(Func<Task> request)
    {
        var restart = new Button { Content = "_Restart now", HorizontalAlignment = HorizontalAlignment.Left };
        restart.Click += async (_, _) =>
        {
            if (!restart.IsEnabled) return;
            restart.IsEnabled = Back.IsEnabled = false;
            Feedback.Text = "Requesting a Windows restart…";
            try
            {
                await Dispatcher.Yield(DispatcherPriority.Background);
                await request();
                Feedback.Text = "Restart requested. Sign back in with the same account and reopen Setup if it does not start automatically.";
            }
            catch (Exception error)
            {
                // ERROR_CANCELLED is the normal result of declining the UAC prompt.
                var reason = error is Win32Exception { NativeErrorCode: 1223 }
                    ? "Restart approval was canceled." : $"Windows could not restart this PC. {error.Message}";
                Feedback.Text = $"{reason}\n\n{ManualRestart}";
                restart.IsEnabled = Back.IsEnabled = true;
            }
        };
        Fields.Children.Add(restart);
        return restart;
    }

    (Func<SetupInstallation.Resources> Read, Func<bool> IsValid) ResourceFields(Panel panel,
        SetupInstallation.Resources saved, bool editable, Expander? expander = null, Action<bool>? validityChanged = null,
        Action<string, string, bool, bool>? devicesChanged = null, Panel? audioPanel = null, WindowsHost? host = null,
        bool requireChange = false)
    {
        TextBox NumberField(string label, string value, int digits, Func<string, string?> validate, int? processorLimit = null, Panel? fieldPanel = null)
        {
            fieldPanel ??= panel;
            var box = ResourceNumberBox(value, digits);
            box.IsReadOnly = !editable;
            var editor = processorLimit is int limit ? ProcessorEditor(box, limit) : (FrameworkElement)box;
            editor.Margin = new Thickness(0, 0, 0, 9);
            AddField(label, box, fieldPanel, editor);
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
            var error = new TextBlock { Foreground = Brushes.Firebrick, TextWrapping = TextWrapping.Wrap };
            fieldPanel.Children.Add(error);
            void ShowError()
            {
                var message = editable ? validate(box.Text) : null;
                error.Text = message ?? "";
                error.Visibility = message == null ? Visibility.Collapsed : Visibility.Visible;
                AutomationProperties.SetHelpText(box, error.Text);
                if (message != null) box.Foreground = Brushes.Firebrick;
                else box.SetResourceReference(Control.ForegroundProperty, SystemColors.WindowTextBrushKey);
            }
            box.TextChanged += (_, _) => ShowError();
            ShowError();
            return box;
        }
        const uint minimumMemory = DeploymentProfile.MinimumMonitoringMemory;
        uint memoryLimit = (host ?? WindowsHost.Read()).MaximumMemoryMiB;
        string? MemoryError(string value)
        {
            if (memoryLimit < minimumMemory)
                return $"Memory requires at least {minimumMemory:N0} MiB. Only {memoryLimit:N0} MiB is available for WSL. Increase the RAM available to Windows and reopen Setup.";
            return uint.TryParse(value, out var mb) && mb >= minimumMemory && mb <= memoryLimit ? null :
                $"Enter a Memory value from {minimumMemory:N0} to {memoryLimit:N0} MiB.";
        }
        string? ProcessorError(string value) => value.Length == 0 ||
            (uint.TryParse(value, out var count) && count >= 1 && count <= Environment.ProcessorCount) ? null :
            $"Set WSL processors to a whole number from 1 to {Environment.ProcessorCount}, or leave it blank.";
        string memoryLabel = memoryLimit < minimumMemory ? "_Memory (MiB)" :
            $"_Memory ({minimumMemory:N0}–{memoryLimit:N0} MiB on this PC)";
        var ram = NumberField(memoryLabel, saved.Memory.ToString(), memoryLimit.ToString().Length, MemoryError);
        var cpu = NumberField($"WSL _processors (1–{Environment.ProcessorCount}, blank for WSL default)",
            saved.Cpus?.ToString() ?? "", Environment.ProcessorCount.ToString().Length, ProcessorError, Environment.ProcessorCount);
        var adapters = NvidiaAdapters();
        ComboBox Processor(string label, string savedGpu)
        {
            var choices = new ComboBox { IsEnabled = editable, Margin = new Thickness(0, 0, 0, 9) };
            choices.Items.Add(new ComboBoxItem { Content = "CPU (no GPU)", Tag = "" });
            choices.SelectedIndex = 0;
            foreach (var (uuid, name) in adapters)
            {
                bool selected = string.Equals(savedGpu, uuid, StringComparison.OrdinalIgnoreCase);
                var item = new ComboBoxItem { Content = name, Tag = selected ? savedGpu : uuid };
                choices.Items.Add(item);
                if (selected) choices.SelectedItem = item;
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
        const string gpuNote = "Parsing speed can be up to 20 times faster for documents with images.";
        AutomationProperties.SetHelpText(docling, gpuNote);
        panel.Children.Add(new TextBlock { Text = gpuNote, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 6) });
        var parsing = Count("Concurrent parsing _conversions", 1, saved.Pipelines, saved.Parsing);
        var embed = Processor("_FastEmbed device", saved.FastEmbedGpu);
        var audio = new CheckBox { Content = "Install audio transcription", IsChecked = saved.InstallAudio,
            IsEnabled = editable, Margin = new Thickness(0, 4, 0, 8) };
        (audioPanel ?? panel).Children.Add(audio);
        var embedding = Count("Concurrent _embedding requests", 1, saved.Pipelines, saved.Embedding);
        bool autoBudget = saved.PostgresMiB == null, refreshing = false;
        var database = NumberField("_PostgreSQL memory budget (MiB)", saved.SelectedPostgresMiB.ToString(),
            memoryLimit.ToString().Length, _ => null, fieldPanel: audioPanel);
        var budgetHint = new TextBlock { TextWrapping = TextWrapping.Wrap };
        (audioPanel ?? panel).Children.Add(budgetHint);
        var budgetWarning = new TextBlock();
        (audioPanel ?? panel).Children.Add(budgetWarning);
        var recommended = new Button { Content = "Use recommended budget", HorizontalAlignment = HorizontalAlignment.Left };
        if (editable) (audioPanel ?? panel).Children.Add(recommended);
        var embeddingMemory = NumberField("Embedding memory budget (MiB)", saved.EmbeddingMiB.ToString(),
            memoryLimit.ToString().Length, _ => null, fieldPanel: audioPanel);
        var embeddingHint = new TextBlock { TextWrapping = TextWrapping.Wrap };
        (audioPanel ?? panel).Children.Add(embeddingHint);
        var embeddingWarning = new TextBlock();
        (audioPanel ?? panel).Children.Add(embeddingWarning);
        bool EmbeddingValid() => uint.TryParse(embeddingMemory.Text, out var pool) &&
            uint.TryParse(ram.Text, out var total) && pool <= total;
        PostgresMemory Range()
        {
            uint.TryParse(ram.Text, out uint total);
            return PostgresMemory.Size(total, (int?)pipelines.SelectedItem ?? saved.Pipelines,
                (int?)parsing.SelectedItem ?? saved.Parsing, (int?)embedding.SelectedItem ?? saved.Embedding,
                ((ComboBoxItem)docling.SelectedItem).Tag.ToString()!.Length > 0,
                ((ComboBoxItem)embed.SelectedItem).Tag.ToString()!.Length > 0, audio.IsChecked == true, saved.Monitoring,
                embeddingBudget: uint.TryParse(embeddingMemory.Text, out uint pool) ? pool : 0);
        }
        var range = Range();
        bool BudgetValid() => uint.TryParse(database.Text, out var value) && range.Allows(value);
        bool IsValid() => !editable || (MemoryError(ram.Text) == null && ProcessorError(cpu.Text) == null && BudgetValid() && EmbeddingValid());
        void RefreshBudget()
        {
            if (refreshing) return;
            refreshing = true;
            try
            {
                range = Range();
                embeddingHint.Text = !EmbeddingValid() ? "Enter a whole MiB value from zero through the WSL allocation." :
                    range.EmbeddingWarning.Length == 0 ? range.EmbeddingGuidance : "";
                embeddingHint.Visibility = embeddingHint.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
                embeddingHint.Foreground = EmbeddingValid() ? SystemColors.ControlTextBrush : Brushes.Firebrick;
                string embeddingAdvice = EmbeddingValid() ? range.EmbeddingWarning : "";
                SetWarning(embeddingWarning, embeddingAdvice);
                AutomationProperties.SetHelpText(embeddingMemory, (embeddingHint.Text + " " + embeddingAdvice).TrimEnd());
                if (autoBudget) database.Text = range.Suggested == 0 ? "" : range.Suggested.ToString();
                recommended.IsEnabled = !autoBudget && range.Suggested > 0;
                string advice = BudgetValid() ? range.Advice(uint.Parse(database.Text)) : "";
                SetWarning(budgetWarning, advice);
                budgetHint.Text = BudgetValid() ? range.Summary : $"Enter a whole MiB value from {PostgresMemory.ContainerMinimumMiB} through the WSL allocation.";
                AutomationProperties.SetHelpText(database, budgetHint.Text + advice);
                budgetHint.Foreground = BudgetValid() ? SystemColors.ControlTextBrush : Brushes.Firebrick;
                bool valid = IsValid();
                if (validityChanged != null) validityChanged(valid);
                else Next.IsEnabled = valid && (!requireChange || Read() != saved);
            }
            finally { refreshing = false; }
        }
        database.TextChanged += (_, _) => { if (!refreshing) { autoBudget = false; RefreshBudget(); } };
        recommended.Click += (_, _) => { autoBudget = true; RefreshBudget(); };
        embeddingMemory.TextChanged += (_, _) => RefreshBudget();
        ram.TextChanged += (_, _) => RefreshBudget();
        cpu.TextChanged += (_, _) => RefreshBudget();
        RefreshBudget();
        if (!IsValid() && expander != null) expander.IsExpanded = true;
        void DeviceChanged(object sender, RoutedEventArgs args)
        {
            RefreshBudget();
            devicesChanged?.Invoke((string)((ComboBoxItem)docling.SelectedItem).Tag,
                (string)((ComboBoxItem)embed.SelectedItem).Tag, audio.IsChecked == true, IsValid());
        }
        audio.Checked += DeviceChanged;
        audio.Unchecked += DeviceChanged;
        docling.SelectionChanged += DeviceChanged;
        embed.SelectionChanged += DeviceChanged;
        var summary = new TextBlock { TextWrapping = TextWrapping.Wrap };
        panel.Children.Add(summary);
        static string Layout(string service, int total)
        {
            var (replicas, workers) = PostgresMemory.ReplicaLayout(total);
            return $"{service}: {replicas} replicas × {workers} workers = {total} processors.";
        }
        void RefreshSummary()
        {
            if (refreshing) return;
            RefreshBudget();
            if (parsing.SelectedItem is int p && embedding.SelectedItem is int e)
                summary.Text = Layout("Docling", p) + "\n" + Layout("FastEmbed", e);
        }
        pipelines.SelectionChanged += (_, _) =>
        {
            int limit = (int)pipelines.SelectedItem;
            // Replacing the item source temporarily clears the selection.
            // Validate once both concurrency fields represent the new pipeline count.
            refreshing = true;
            try
            {
                foreach (var box in new[] { parsing, embedding })
                {
                    int selected = (int)box.SelectedItem;
                    box.ItemsSource = Enumerable.Range(1, limit);
                    box.SelectedItem = Math.Min(limit, selected);
                }
            }
            finally { refreshing = false; }
            RefreshSummary();
        };
        parsing.SelectionChanged += (_, _) => RefreshSummary();
        embedding.SelectionChanged += (_, _) => RefreshSummary();
        RefreshSummary();
        SetupInstallation.Resources Read()
        {
            if (!editable) return saved;
            var invalid = MemoryError(ram.Text) != null ? ram : ProcessorError(cpu.Text) != null ? cpu : !BudgetValid() ? database : !EmbeddingValid() ? embeddingMemory : null;
            if (invalid != null)
            {
                if (expander != null) expander.IsExpanded = true;
                panel.UpdateLayout();
                invalid.Focus();
                invalid.BringIntoView();
                throw new FieldValidationException();
            }
            uint mb = uint.Parse(ram.Text);
            uint? processors = cpu.Text.Length == 0 ? null : uint.Parse(cpu.Text);
            return new(mb, processors, (string)((ComboBoxItem)docling.SelectedItem).Tag, (string)((ComboBoxItem)embed.SelectedItem).Tag,
                (int)pipelines.SelectedItem, (int)parsing.SelectedItem, (int)embedding.SelectedItem, audio.IsChecked == true, autoBudget ? null : uint.Parse(database.Text), saved.Monitoring, uint.Parse(embeddingMemory.Text));
        }
        return (Read, IsValid);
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

    internal TextBox ResourceNumberBox(string value, int digits)
    {
        // Reserve an editable digit so a replacement can be inserted before deleting the old digit.
        var box = new TextBox { Text = value, MaxLength = digits + 1, MinWidth = 64, MinHeight = 32,
            HorizontalAlignment = HorizontalAlignment.Left, Template = (ControlTemplate)FindResource("ResourceNumberTemplate") };
        box.Width = (box.MaxLength + 2) * box.FontSize;
        return box;
    }

    internal FrameworkElement ProcessorEditor(TextBox box, int maximum)
    {
        var row = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Left };
        row.Children.Add(box);
        Button Arrow(string glyph, string name, int change)
        {
            var button = new Button { Content = glyph, MinWidth = 32, Margin = new Thickness(3, 0, 0, 0), ToolTip = name };
            AutomationProperties.SetName(button, name);
            button.Click += (_, _) => Step(change);
            row.Children.Add(button);
            return button;
        }
        // Zero represents the empty WSL-default selection, one step below the minimum.
        int Current() => int.TryParse(box.Text, out var value) ? value : 0;
        void Step(int change)
        {
            int value = (int)Math.Clamp((long)Current() + change, 0, maximum);
            box.Text = value == 0 ? "" : value.ToString();
            box.CaretIndex = box.Text.Length;
        }
        var up = Arrow("▲", "Increase WSL processors", 1);
        var down = Arrow("▼", "Decrease WSL processors", -1);
        void Refresh()
        {
            up.IsEnabled = !box.IsReadOnly && Current() < maximum;
            down.IsEnabled = !box.IsReadOnly && box.Text.Length > 0;
        }
        box.TextChanged += (_, _) => Refresh();
        box.PreviewKeyDown += (_, e) =>
        {
            if (box.IsReadOnly || e.Key is not (Key.Up or Key.Down) || Keyboard.Modifiers != ModifierKeys.None) return;
            if (e.Key == Key.Up && up.IsEnabled) Step(1);
            if (e.Key == Key.Down && down.IsEnabled) Step(-1);
            e.Handled = true;
        };
        Refresh();
        return row;
    }

    static void AddField(string title, Control field, Panel parent, FrameworkElement? editor = null)
    {
        var label = new Label { Content = title, Target = field, Padding = new Thickness(0, 2, 0, 3) };
        AutomationProperties.SetLabeledBy(field, label);
        parent.Children.Add(label); parent.Children.Add(editor ?? field);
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

    async void UninstallClick(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        Uninstall.IsEnabled = false;
        try
        {
            // The cached Burn bundle owns confirmation, worker shutdown and MSI removal.
            // Keep this page alive so cancelling the bundle returns to the current step.
            var launch = launchingBundle ?? Microsoft.Win32.Registry.GetValue(
                @"HKEY_CURRENT_USER\Software\Context B\RokoRAG\Diagnostics", "LastBundleLaunch", null) as string;
            var record = launch == null ? null : JsonNode.Parse(launch);
            string? bundle = null;
            if (Guid.TryParse((string?)record?["ProviderKey"], out var id))
                bundle = Microsoft.Win32.Registry.GetValue(
                    $@"HKEY_LOCAL_MACHINE\Software\Microsoft\Windows\CurrentVersion\Uninstall\{id:B}",
                    "BundleCachePath", null) as string;
            if (!File.Exists(bundle))
            {
                var select = new Microsoft.Win32.OpenFileDialog
                {
                    Title = "Locate RokoRAG Setup to uninstall", Filter = "RokoRAG Setup (*.exe)|*.exe",
                    FileName = "RokoRAG-Setup.exe"
                };
                if (select.ShowDialog(this) != true) return;
                bundle = select.FileName;
            }
            using var process = Process.Start(new ProcessStartInfo(bundle, "/uninstall") { UseShellExecute = false })
                ?? throw new IOException("Could not open RokoRAG uninstall.");
            await process.WaitForExitAsync();
            if (process.ExitCode is not (0 or 1602 or 3010))
                Feedback.Text = $"RokoRAG uninstall exited with code {process.ExitCode}.";
        }
        catch (Exception error) { Feedback.Text = error.Message; }
        finally { Uninstall.IsEnabled = true; }
    }

    async void NextClick(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        try
        {
            if (primaryAction != null) { await primaryAction(); return; }
            if (control || step == 8) { await OpenConsole(); return; }
            collect();
            if (step == 2 && (replacementInput.HasValue || resumeBackupSelection) && !File.Exists(SetupInstallation.ProfilePath))
            {
                if (!await ReviewBackup()) return;
            }
            if (step >= 6) { await Install(); return; }
            step++; Render();
        }
        catch (FieldValidationException) { Feedback.Text = ""; }
        catch (Exception error)
        {
            Feedback.Text = error.Message;
            Feedback.UpdateLayout();
            Feedback.BringIntoView();
        }
    }

    void SetInstalling(bool active)
    {
        busy = active;
        Uninstall.Visibility = active ? Visibility.Collapsed : Visibility.Visible;
    }

    void SetUpdating(bool active)
    {
        updating = active;
        SetInstalling(active);
    }

    async Task Install()
    {
        if (busy) return;
        lastFailure = null;
        installSteps.Clear();
        installError = null;
        void Report(string operation)
        {
            installSteps.Add((DateTimeOffset.UtcNow, operation));
            Feedback.Text = operation + "…";
        }
        SetInstalling(true);
        step = 7; Render();
        Next.IsEnabled = false; Cancel.IsEnabled = false;
        var inputs = new InstallInputs { Username = administrator, Email = email, Password = administratorSecret, InstanceName = instanceName };
        MachineBroker? installBroker = null;
        try
        {
            Report("Checking storage and saving setup choices");
            if (diskSpace.StorageError(storage, draftResources.DoclingGpu, draftResources.FastEmbedGpu, draftResources.InstallAudio) is string diskError)
                throw new IOException(diskError);
            if (!File.Exists(SetupInstallation.ProfilePath))
            {
                if ((administratorSecret == null && BackupReview.PendingReplacement == null) || (!SetupInstallation.HasNative && nativeSecret == null))
                    throw new InvalidOperationException("Review the File access and Administrator steps before retrying.");
                SetupInstallation.ValidateAddress(address);
                Installation.CheckPort(port);
                SetupInstallation.CreateProfile(address, port, storage, draftResources);
            }
            else SetupInstallation.SaveDraftResources(draftResources, storage);
            attemptOpening = CurrentOpening;
            SetupInstallation.SaveResume(new(account, atSignIn, createLocalAccount, attemptOpening, instanceName));
            Report("Checking whether deployment is already running");
            if (!SetupInstallation.IsRunning())
            {
                Report("Checking the HTTPS certificate settings");
                if (acmeSelection is { } acme)
                {
                    var candidate = await Task.Run(() => acme.Stage(SetupInstallation.Source, probeRunning: false));
                    Installation.Write(SetupInstallation.ProfilePath, candidate.ToJsonString());
                    acmeSelection = null;
                }
                else if (suppliedCertificate is { } selection)
                {
                    Feedback.Text = "Checking the supplied HTTPS certificate…";
                    var revision = await Task.Run(() => AdvancedConfiguration.StageCertificate(selection, SetupInstallation.Source));
                    AdvancedConfiguration.SaveDraftCertificate(revision);
                    suppliedCertificate = null;
                }
                else if (useGeneratedCertificate &&
                         (string?)DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["ingress"]?["mode"] is "manual" or "acme")
                    AdvancedConfiguration.SaveDraftCertificate(Guid.NewGuid().ToString("N"), generated: true);
                Report("Requesting Windows approval and connecting to the administrator helper");
                var machine = installBroker = await RequestWindowsApproval("check and configure the Native file service");
                var deploymentDisk = Path.Combine(DeploymentProfile.Read(SetupInstallation.ProfilePath).Storage, SetupInstallation.Name);
                await Task.Run(() => machine.Run(new { operation = "register-deployment", disk = deploymentDisk }));
                Report("Checking the WSL session name");
                await Task.Run(SetupInstallation.CheckSessionName);
                Report("Inspecting the Native file service");
                var inspection = await Task.Run(() => machine.Run(new { operation = "native-inspect" }));
                bool replaceNative = (bool?)inspection["update"] == true;
                if (replaceNative && !await Decide("Update the Native file service?",
                    "Setup will update and restart the service. It keeps the Windows account, service identity, and encryption keys. File access is briefly interrupted.", "_Update Native"))
                    throw new InvalidOperationException("Native needs to be updated before setup can continue. Select Retry when you are ready.");
                Report(replaceNative ? "Updating and restarting the Native file service" : "Configuring the Native file service");
                var status = await Task.Run(() => machine.Run(new { operation = "native", account, password = nativeSecret, createLocal = createLocalAccount, replaceNative }));
                nativeSecret = null;
                Report("Preparing the Console certificate");
                var installation = SetupInstallation.Open();
                var certificate = await Task.Run(installation.PrepareCertificate);
                Report("Checking trust for the Console certificate");
                await ApproveCertificateTrust(certificate);
                Report("Checking the Native pairing");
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
                Report("Staging and verifying the release, then starting the deployment");
                if (BackupReview.PendingReplacement is { } recovery)
                {
                    if (replacementInput == null)
                    {
                        var media = SelectRecoveryFiles();
                        if (media == null) throw new OperationCanceledException("Select the backup and private age identity to resume recovery.");
                        replacementInput = media;
                    }
                    var selected = replacementInput.Value;
                    string identityKey = BackupReview.ReadIdentity(selected.Key);
                    var progress = new Progress<string>(message => Feedback.Text = ShowActivity(message));
                    string summary = await Task.Run(() => UpgradeCoordinator.RestoreBackup(selected.Package, identityKey, recovery,
                        progress, ChooseRestoreSync, machine, inputs));
                    replacementInput = null;
                    await Task.Run(() => RegisterInstalledPairing(machine));
                    step = 8;
                    Render();
                    Feedback.Text = "Backup restored. The Console is ready.\n" + summary;
                    return;
                }
                if (!UpgradeCoordinator.CanReview(SetupInstallation.CurrentStatus()))
                    await Task.Run(() => SetupInstallation.Start(inputs));
            }
            Report("Waiting for deployment readiness");
            try { await WaitForDeployment(); }
            catch (InvalidOperationException) when (UpgradeCoordinator.CanReview(SetupInstallation.CurrentStatus()))
            {
                var reviewed = SetupInstallation.CurrentStatus();
                var volume = reviewed.Migration!.Volume;
                if (!await Decide("Recover the incomplete installation?",
                    $"Database {volume} was migrated by an earlier release. Setup will verify a recovery copy of the stopped database and its settings before trying the incoming migration. If startup fails, Setup will restore the incomplete installation.",
                    "_Create recovery copy and continue"))
                    throw new OperationCanceledException("Database recovery was deferred. The saved migration is preserved.");
                Report("Recovering the incomplete installation");
                var progress = new Progress<string>(message => Feedback.Text = ShowActivity(message));
                await Task.Run(() => UpgradeCoordinator.RunIncomplete(reviewed, inputs, progress));
            }
            administratorSecret = null;
            if (installBroker != null) await Task.Run(() => RegisterInstalledPairing(installBroker));
            step = 8; Render();
            Feedback.Text = SetupInstallation.CurrentStatus().Error ?? "";
        }
        catch (Exception error)
        {
            ShowInstallFailure(installSteps[^1].Operation, error);
        }
        finally
        {
            SetInstalling(false);
            installBroker?.Dispose();
            if (Fields.Children.OfType<ProgressBar>().FirstOrDefault() is { } bar)
                bar.Visibility = Visibility.Collapsed;
            Cancel.IsEnabled = true; Next.IsEnabled = true;
        }
    }

    static void RegisterInstalledPairing(MachineBroker machine)
    {
        var installation = SetupInstallation.Open();
        var identity = JsonNode.Parse(File.ReadAllText(Path.Combine(installation.State, "identity", "identity.json")));
        var controller = Guid.Parse((string)identity!["controller_id"]!);
        var disk = Path.Combine(DeploymentProfile.Read(SetupInstallation.ProfilePath).Storage, SetupInstallation.Name);
        machine.Run(new { operation = "register-deployment", disk, controller });
    }

    void ShowInstallFailure(string operation, Exception error)
    {
        ShowActivity("");
        installError = error;
        lastFailure = $"{operation} failed. {error.Message}";
        Heading.Text = "Installation failed";
        Description.Text = $"{error.Message}\n\nFailed step: {operation}\n\nResource settings: {ResourceSummary()}";
        Feedback.Text = "";
        Fields.Children.Clear();
        AddButton("_Review setup choices", () => { step = 2; Render(); });
        AddButton("_Copy diagnostics", CopyDiagnostics);
        AddButton("Save _diagnostics", SaveDiagnostics);
        WizardScroll.ScrollToTop();
        Heading.BringIntoView();
        if (UIElementAutomationPeer.ListenerExists(AutomationEvents.Notification))
            UIElementAutomationPeer.CreatePeerForElement(Heading)?.RaiseNotificationEvent(
                AutomationNotificationKind.ActionAborted, AutomationNotificationProcessing.ImportantMostRecent,
                $"{Heading.Text}. {error.Message}", "Installation");
    }

    Task WaitForDeployment() =>
        MonitorDeployment(SetupInstallation.CurrentStatus, ShowDeploymentProgress, Task.Delay);

    // The worker owns readiness decisions while the wizard observes its progress.
    internal static async Task MonitorDeployment(Func<SetupInstallation.Status> read,
        Action<SetupInstallation.Status> report, Func<int, Task> delay)
    {
        const int refreshMilliseconds = 700;
        int sharingConflicts = 0;
        while (true)
        {
            SetupInstallation.Status status;
            try { status = read(); }
            // Allow brief Windows sharing violations to clear over three normal refreshes.
            catch (IOException error) when ((error.HResult & 0xffff) == 32 && sharingConflicts < 3)
            {
                sharingConflicts++;
                await delay(refreshMilliseconds);
                continue;
            }
            sharingConflicts = 0;
            if (status.Stage is "failed" or "stopped") throw new InvalidOperationException(status.Error ?? "The deployment stopped before it was ready.");
            if (status.Stage == "ready") return;
            report(status);
            await delay(refreshMilliseconds);
        }
    }

    void ShowDeploymentProgress(SetupInstallation.Status status)
    {
        var stage = status.Stage switch
        {
            "pairing" => "Connecting RokoRAG to Native…", "images" => "Getting the RokoRAG application. This can take several minutes…",
            "database" => "Preparing the encrypted database…", "migration" => "Migrating the encrypted database…",
            "administrator" => "Verifying the Console administrator…",
            "services" => "Starting and checking application services…", "verifying" => "Checking the Console address…", _ => "Starting RokoRAG…"
        };
        string activity = ShowActivity(status.Activity ?? "");
        var message = activity.Length == 0 ? stage : $"{stage}\n{activity}";
        if (Feedback.Text != message) Feedback.Text = message;
    }

    void CheckMigrationAgain(object sender, RoutedEventArgs e) => MigrationEvents.CheckAgain(SetupInstallation.Name);
    void SaveMigrationDiagnostics(object sender, RoutedEventArgs e) => SaveDiagnostics();

    readonly Stopwatch migrationElapsed = new();
    DispatcherTimer? migrationTimer;

    void UpdateMigrationClock(bool monitoring)
    {
        if (monitoring == migrationElapsed.IsRunning) return;
        MigrationDuration.Visibility = monitoring ? Visibility.Visible : Visibility.Collapsed;
        if (!monitoring)
        {
            migrationTimer?.Stop();
            migrationElapsed.Reset();
            return;
        }
        migrationElapsed.Start();
        MigrationDuration.Text = "0:00 elapsed";
        migrationTimer ??= new DispatcherTimer(TimeSpan.FromSeconds(1), DispatcherPriority.Background,
            (_, _) => MigrationDuration.Text = $"{(int)migrationElapsed.Elapsed.TotalMinutes}:{migrationElapsed.Elapsed.Seconds:00} elapsed",
            Dispatcher);
        migrationTimer.Start();
    }

    string ShowActivity(string message)
    {
        var monitoring = MigrationEvents.IsMonitoring(message);
        UpdateMigrationClock(monitoring);
        MigrationActions.Visibility = message.StartsWith(MigrationEvents.Unavailable) || message.StartsWith(MigrationEvents.Reconnecting)
            ? Visibility.Visible : Visibility.Collapsed;
        // The activity channel is also consumed by older wizards as plain text.
        // The first line stays visible while the layer window follows new output.
        int split = message.StartsWith("Pulling ", StringComparison.Ordinal) ? message.IndexOf('\n') : -1;
        string layers = split < 0 ? "" : message[(split + 1)..];
        PullLayers.Visibility = layers.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        if (PullLayers.Text != layers)
        {
            PullLayers.Text = layers;
            PullLayers.ScrollToEnd();
        }
        return split < 0 ? message : message[..split];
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

    enum HttpsChoice { Generated, Provided, LetsEncrypt }

    // A resumed install inherits the saved ingress mode until the user commits
    // a replacement. Review and the radio group must resolve it identically.
    (HttpsChoice Choice, string Description) SelectedHttps(string hostname)
    {
        if (acmeSelection != null) return (HttpsChoice.LetsEncrypt, $"Let's Encrypt for {acmeSelection.Hostname} (Cloudflare DNS)");
        if (suppliedCertificate != null) return (HttpsChoice.Provided, $"{Path.GetFileName(suppliedCertificate.Certificate)} — {certificateSummary}");
        if (!useGeneratedCertificate && File.Exists(SetupInstallation.ProfilePath))
        {
            var ingress = DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["ingress"];
            string savedHost = (string?)ingress?["hostname"] ?? hostname;
            if ((string?)ingress?["mode"] == "manual") return (HttpsChoice.Provided, $"Previously provided certificate for {savedHost}");
            if ((string?)ingress?["mode"] == "acme") return (HttpsChoice.LetsEncrypt, $"Let's Encrypt for {savedHost} (Cloudflare DNS)");
        }
        return (HttpsChoice.Generated, "Generated on this PC");
    }

    void ShowCertificateOptions(TextBox host)
    {
        var options = new Dictionary<HttpsChoice, (RadioButton Button, TextBlock Detail)>();
        void Refresh()
        {
            var selected = SelectedHttps(host.Text);
            foreach (var (choice, option) in options)
            {
                bool active = choice == selected.Choice;
                option.Button.IsChecked = active;
                option.Detail.Text = active ? selected.Description : "";
                option.Detail.Visibility = active && choice != HttpsChoice.Generated ? Visibility.Visible : Visibility.Collapsed;
            }
        }

        void Add(HttpsChoice choice, string label, Func<Task> choose)
        {
            var radio = new RadioButton { Content = label, GroupName = "ConsoleHttps", Margin = new Thickness(0, 8, 0, 0) };
            var detail = new TextBlock { Margin = new Thickness(20, 2, 0, 0), TextWrapping = TextWrapping.Wrap };
            options.Add(choice, (radio, detail));
            Fields.Children.Add(radio);
            Fields.Children.Add(detail);
            radio.Click += async (_, _) =>
            {
                // WPF checks the clicked radio before raising Click. Until its
                // form is accepted, the previous configuration remains in force.
                Refresh();
                if (busy) return;
                try { Feedback.Text = ""; await choose(); }
                catch (Exception error) { Feedback.Text = error.Message; }
                finally { Refresh(); }
            };
        }

        Add(HttpsChoice.Generated, "_Generate a certificate on this PC", () =>
        {
            suppliedCertificate = null;
            certificateSummary = null;
            acmeSelection = null;
            useGeneratedCertificate = true;
            return Task.CompletedTask;
        });
        Add(HttpsChoice.Provided, "_Provide a certificate…", async () =>
        {
            string hostname = host.Text.Trim().ToLowerInvariant();
            SetupInstallation.ValidateAddress(hostname);
            var result = await ReadCertificate(hostname);
            if (result is not { } certificate) return;
            certificateSummary = CertificateSummary(certificate.Info);
            suppliedCertificate = certificate.Input;
            acmeSelection = null;
            useGeneratedCertificate = false;
        });
        Add(HttpsChoice.LetsEncrypt, "Use _Let's Encrypt with Cloudflare DNS…", async () =>
        {
            var result = await ReadAcme(host.Text, allowHostnameChange: !host.IsReadOnly);
            if (result == null) return;
            acmeSelection = result;
            host.Text = result.Hostname;
            suppliedCertificate = null;
            certificateSummary = null;
            useGeneratedCertificate = false;
        });
        Refresh();
    }

    static string CertificateSummary(JsonObject info) =>
        $"{info["subject"]}. Expires {DateTimeOffset.Parse((string)info["expires"]!):d}.";

    async Task<(CertificateInput Input, JsonObject Info)?> ReadCertificate(string hostname, string? payload = null)
    {
        var fields = new CertificateFields(this);
        (CertificateInput, JsonObject)? selection = null;
        try
        {
            bool accepted = await Decide("Provide an HTTPS certificate",
                $"Choose a certificate that covers {hostname}.", "_Validate certificate", fields, async () =>
                {
                    var input = fields.Read();
                    var info = await Task.Run(() => AdvancedConfiguration.ValidateCertificate(hostname, input, payload ?? SetupInstallation.Source));
                    selection = (input, info);
                });
            return accepted ? selection : null;
        }
        finally { fields.ClearPassword(); }
    }

    async Task<AcmeSettings?> ReadAcme(string hostname, bool allowHostnameChange)
    {
        var panel = new StackPanel();
        var host = new TextBox { Text = hostname, IsReadOnly = !allowHostnameChange };
        var contact = new TextBox();
        if (File.Exists(SetupInstallation.ProfilePath))
            contact.Text = (string?)DeploymentProfile.Read(SetupInstallation.ProfilePath).Document["ingress"]?["email"] ?? "";
        var token = new PasswordBox();
        foreach (var (label, field) in new (string, Control)[] {
            ("Console hostname", host), ("Let's Encrypt account email", contact), ("Cloudflare API token", token) })
        {
            panel.Children.Add(new Label { Content = label, Target = field });
            panel.Children.Add(field);
        }
        AcmeSettings? result = null;
        try
        {
            bool accepted = await Decide("Let's Encrypt (Cloudflare DNS)",
                "Use a hostname in a public Cloudflare zone that resolves to this PC for Console users. The token needs Zone Read and DNS Edit for that zone. Traefik manages the TXT record and renews the certificate automatically.",
                "_Use Let's Encrypt", panel, () =>
                {
                    result = new AcmeSettings(host.Text.Trim().ToLowerInvariant(), contact.Text.Trim(), token.Password);
                    result.Validate();
                    return Task.CompletedTask;
                });
            return accepted ? result : null;
        }
        finally { token.Clear(); }
    }

    async Task ChangeAcme(SetupRelease release, string? editorProfile = null, Func<SetupInstallation.Resources>? readResources = null)
    {
        if (busy) return;
        busy = updating = true;
        try
        {
            string reviewed = File.ReadAllText(SetupInstallation.ProfilePath);
            if (editorProfile != null && editorProfile != reviewed)
                throw new InvalidOperationException("Installation settings changed. Reopen the editor before applying HTTPS.");
            var resources = readResources?.Invoke();
            bool saveResources = resources != null && resources != SetupInstallation.Resources.FromProfile(DeploymentProfile.Parse(reviewed));
            var selection = await ReadAcme(SetupInstallation.ConsoleUri().Host, allowHostnameChange: true);
            if (selection == null || !await Decide("Apply automatic HTTPS?",
                $"Request a certificate for {selection.Hostname} using Cloudflare DNS, then restart RokoRAG. Setup will check the Console before completing the change." +
                (saveResources ? " This also saves your edited resource settings." : ""), "_Apply certificate")) return;
            using var operation = LockControl();
            if (SetupRelease.Active != release || reviewed != File.ReadAllText(SetupInstallation.ProfilePath))
                throw new InvalidOperationException("Installation settings changed. Reopen the editor before applying HTTPS.");
            Feedback.Text = "Checking Let's Encrypt issuance and the served certificate…";
            await Task.Run(() =>
            {
                var candidate = selection.Stage(release.Payload, SetupInstallation.IsRunning());
                if (saveResources) resources!.Apply(candidate);
                AdvancedConfiguration.ApplyProfile(candidate, release, reviewedProfile: reviewed);
            });
            if (control) ShowControl(); else ShowInstalledSetup();
            Feedback.Text = $"Let's Encrypt HTTPS is ready for {selection.Hostname}.";
        }
        catch (Exception error) { Feedback.Text = error.Message; }
        finally { busy = updating = false; }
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
            if (pending.BackupRestore)
            {
                Heading.Text = "Backup restore needs attention";
                Description.Text = "Finish publishing the verified database or recover the previous installation.";
                SetSetupAction("_Resume recovery", async () =>
                {
                    busy = updating = true;
                    Next.IsEnabled = Cancel.IsEnabled = false;
                    try
                    {
                        using var machine = pending.Phase is "candidate" or "restoring" or "roots"
                            ? await RequestWindowsApproval("reload the paired Native service during rollback") : null;
                        var progress = new Progress<string>(message => Feedback.Text = ShowActivity(message));
                        await Task.Run(() => UpgradeCoordinator.ResumeBackupRestore(pending, progress, machine));
                        if (pending.Previous == null && pending.Phase != "committed")
                        {
                            Restore();
                            step = 1;
                            _ = Dispatcher.BeginInvoke(new Action(Render));
                        }
                        else ShowSetupCompletion(pending.Phase == "committed" ? "Backup restored" : "Previous installation recovered",
                            pending.Phase == "committed" || pending.RestartOnRollback ? "The Console is ready." : "RokoRAG is stopped.");
                    }
                    catch (Exception error) { lastFailure = error.Message; ShowInstalledSetup(); Feedback.Text = error.Message; }
                    finally { busy = updating = false; Cancel.IsEnabled = true; }
                });
                return;
            }
            Heading.Text = "A RokoRAG update needs attention";
            Description.Text = pending.ReviewedMigration != null
                ? $"Setup will finish publishing version {pending.Target.Version} or restore the incomplete installation from its recovery copy."
                : $"Update from {pending.Previous!.Version} to {pending.Target.Version}. Setup will finish the update or recover the previous release.";
            Feedback.Text = lastFailure ?? pending.Failure ?? "";
            SetSetupAction("_Resume update", () => UpdateInstallation(resume: true));
        }
        else if (AdvancedConfiguration.Pending)
        {
            Heading.Text = "Setup settings need recovery";
            Description.Text = "Restore the previous settings before making more changes.";
            if (SetupRelease.Active is { } installed)
                SetSetupAction("_Recover settings", async () =>
                {
                    busy = updating = true;
                    Next.IsEnabled = Cancel.IsEnabled = false;
                    try { await Task.Run(() => AdvancedConfiguration.Recover(installed)); lastFailure = null; }
                    catch (Exception error) { lastFailure = error.Message; }
                    finally { busy = updating = false; ShowInstalledSetup(); }
                });
        }
        else if (SetupRelease.Active == SetupRelease.Incoming)
        {
            if (MaintenanceStop.Pending)
            {
                Heading.Text = "Resume the installed release";
                Description.Text = "A previous maintenance operation stopped RokoRAG. Resume the installed release before changing its settings.";
                SetSetupAction("_Resume RokoRAG", async () => { if (await RestoreInstallerStop()) ShowInstalledSetup(); });
                return;
            }
            ShowSettingsEditor(SetupRelease.Incoming, File.ReadAllText(SetupInstallation.ProfilePath));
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
                    SetSetupAction("_Review update again", () => ConfigureUpdate(versions));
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

    Task ConfigureUpdate((SetupRelease Previous, SetupRelease Target) versions, bool edit = false)
    {
        var saved = SetupInstallation.Resources.FromProfile(DeploymentProfile.Read(SetupInstallation.ProfilePath));
        updateResources ??= saved with { Memory = Math.Max(saved.Memory, DeploymentProfile.MinimumMonitoringMemory), Monitoring = true };
        if (!edit && !reviewSettings && updateResources.Budget.Allows(updateResources.SelectedPostgresMiB)) return ReviewUpdate(versions, updateResources);
        PresentUpdatePage();
        Heading.Text = "Advanced settings";
        Description.Text = "Choose the resources to use after the update.";
        var fields = ResourceFields(Fields, updateResources, editable: true);
        SetSetupAction("_Next", () =>
        {
            updateResources = fields.Read();
            return ReviewUpdate(versions, updateResources);
        }, fields.IsValid());
        return Task.CompletedTask;
    }

    internal async Task ReviewUpdate((SetupRelease Previous, SetupRelease Target) versions, SetupInstallation.Resources? resources,
        Func<(string Description, UpgradeCoordinator.DriveBudget[] Drives)>? inspect = null)
    {
        PresentUpdatePage();
        // Each visit has its own estimate so a late result can't enable an
        // action on a different visit after Back or Cancel.
        var review = updateReview = new object();
        reviewedUpdate = null;
        updateSpace = null;
        Heading.Text = "Review update";
        Description.Text = $"Update from {versions.Previous.Version} to {versions.Target.Version}.";
        Back.IsEnabled = true;
        Back.Visibility = Visibility.Visible;
        if (resources != null) reviewBack = () => _ = ConfigureUpdate(versions, edit: true);
        SetSetupAction("_Install update", () => UpdateInstallation(resume: false, reviewed: versions, resources: resources));
        Next.IsEnabled = false;
        Feedback.Text = "";
        SetReviewStatus("Checking cached images and available disk space…", checking: true);
        // Inspecting a stopped installation temporarily owns its WSL session.
        // Let it close before Back or Cancel can restart the installed release.
        SetUpdating(true);
        Back.IsEnabled = Cancel.IsEnabled = false;
        Back.Focus();
        try
        {
            var (description, drives, plan) = await Task.Run(() =>
            {
                if (inspect == null) return InspectUpdate(versions, resources);
                var fixture = inspect();
                return (fixture.Description, fixture.Drives, (UpgradeCoordinator.UpdateReview?)null);
            });
            if (updateReview != review) return;
            reviewedUpdate = plan;
            Description.Text = description;
            if (resources != null)
            {
                foreach (string message in new[] { resources.Budget.Advice(resources.SelectedPostgresMiB), resources.Budget.EmbeddingWarning })
                {
                    if (string.IsNullOrWhiteSpace(message)) continue;
                    var warning = new TextBlock();
                    SetWarning(warning, message);
                    Fields.Children.Add(warning);
                }
            }
            updateSpace = drives;
            Description.Text += "\n\n" + string.Join("\n\n", drives.Select(d => d.Report)) +
                "\n\nWindows checks the Native service snapshot separately during administrator approval. " +
                "Allow an additional 10 GiB for future index growth.";
            var shortages = drives.Where(d => d.Available < d.Peak).Select(d =>
                $"Free another {Math.Ceiling((d.Peak - d.Available) / 1e7) / 100:N2} GB on {d.Drive}.").ToArray();
            SetReviewStatus(string.Join(" ", shortages));
            Next.IsEnabled = shortages.Length == 0;
            if (!Next.IsEnabled)
            {
                AddButton("_Recheck disk space", () => _ = ReviewUpdate(versions, resources, inspect));
                AddButton("Save _diagnostics", SaveDiagnostics);
            }
        }
        catch (Exception error)
        {
            if (updateReview == review)
            {
                var reason = error.Message.Split(['\r', '\n'], StringSplitOptions.RemoveEmptyEntries).FirstOrDefault();
                if (reason?.Length > 160) reason = reason[..160] + "…";
                SetReviewStatus($"Update check failed. {reason} Go back to try again.");
                Feedback.Text = error.Message;
            }
        }
        finally
        {
            if (updateReview == review)
            {
                SetUpdating(false);
                Back.IsEnabled = Cancel.IsEnabled = true;
            }
        }
    }

    // HotTrack follows the user's Windows palette, including High Contrast.
    // Give assistive technology the warning text without announcing the decorative glyph.
    static void SetWarning(TextBlock block, string message)
    {
        message = message.Trim();
        block.TextWrapping = TextWrapping.Wrap;
        block.SetResourceReference(TextBlock.ForegroundProperty, SystemColors.HotTrackBrushKey);
        block.Text = message.Length == 0 ? "" : "⚠ " + message;
        AutomationProperties.SetName(block, message.Length == 0 ? "" : "Warning: " + message);
        block.Visibility = message.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
    }

    void SetReviewStatus(string message, bool checking = false)
    {
        ReviewProgress.IsIndeterminate = checking;
        ReviewProgress.Visibility = checking ? Visibility.Visible : Visibility.Collapsed;
        ReviewStatus.Visibility = message.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
        ReviewStatusText.Text = message;
        ReviewStatusText.Foreground = checking || SystemParameters.HighContrast ? SystemColors.ControlTextBrush : Brushes.Firebrick;
        if (message.Length != 0 && UIElementAutomationPeer.ListenerExists(AutomationEvents.LiveRegionChanged))
            UIElementAutomationPeer.CreatePeerForElement(ReviewStatusText)?.RaiseAutomationEvent(AutomationEvents.LiveRegionChanged);
    }

    static (string, UpgradeCoordinator.DriveBudget[], UpgradeCoordinator.UpdateReview?) InspectUpdate((SetupRelease Previous, SetupRelease Target) versions,
        SetupInstallation.Resources? resources)
    {
        string description = $"Update from {versions.Previous.Version} to {versions.Target.Version}.";
        if (SetupInstallation.IsRunning())
            description += "\n\nThe Console and search will be unavailable while Setup updates RokoRAG.";
        else
        {
            description = $"RokoRAG {versions.Previous.Version} is stopped. Choose Install update to update to {versions.Target.Version}";
            description += MaintenanceStop.Matches(versions.Previous.Id)
                ? $", or Cancel to restart {versions.Previous.Version}." : ".";
        }
        description += "\n\nYour existing sign-in, Native pairing, and indexed data will be kept.";
        if (resources != null)
        {
            var profile = DeploymentProfile.Read(SetupInstallation.ProfilePath);
            description += $"\n\nPostgreSQL memory budget: {resources.SelectedPostgresMiB} MiB. {resources.Budget.Summary}";
            if (resources.Budget.EmbeddingWarning.Length == 0) description += "\n" + resources.Budget.EmbeddingGuidance;
            description += "\nThis update includes SigNoz monitoring.";
            if (resources.Memory != profile.Memory)
                description += $" WSL memory will change from {profile.Memory} to {resources.Memory} MiB.";
            description += $"\n\nConsole address: {SetupInstallation.ConsoleUri()}\nStorage: {profile.Storage}";
            description += $"\n\nMemory: {resources.Memory} MiB\nWSL processors: {resources.Cpus?.ToString() ?? "WSL default"}" +
                $"\nFile pipelines: {resources.Pipelines}\nDocling: {resources.Parsing} concurrent conversions · {Device(resources.DoclingGpu)}" +
                $"\nFastEmbed: {resources.Embedding} concurrent requests · {Device(resources.FastEmbedGpu)}" +
                $"\nInstall audio transcription: {(resources.InstallAudio ? "Yes" : "No")}";
            static string Device(string gpu) => gpu.Length == 0 ? "CPU" : gpu;
        }
        var review = UpgradeCoordinator.ReviewSpace(resources);
        return (description + "\n\n" + review.Summary, review.Drives, review);
    }

    internal void ShowSettingsEditor(SetupRelease release, string reviewedProfile, WindowsHost? host = null)
    {
        editingInstalledSettings = true;
        var profile = DeploymentProfile.Parse(reviewedProfile);
        var saved = SetupInstallation.Resources.FromProfile(profile);
        var address = new UriBuilder("https", (string)profile.Document["ingress"]!["hostname"]!, profile.HttpsPort).Uri;
        Heading.Text = "Change RokoRAG settings";
        Description.Text = $"Installed version: {release.Version}\nStorage folder: {profile.Storage}\nConsole address: {address}";
        var panel = new StackPanel();
        Fields.Children.Add(panel);
        var fields = ResourceFields(panel, saved, editable: true, host: host, requireChange: true);
        var httpsOptions = new StackPanel();
        Fields.Children.Add(new Expander { Header = "Advanced HTTPS settings", Content = httpsOptions });
        AddButton("_Let's Encrypt (Cloudflare DNS)…", async () => await ChangeAcme(release, reviewedProfile, fields.Read), httpsOptions);
        AddButton("_Restore from backup…", async () => await ReviewBackup());
        AddButton("Backup and restore help", () => OpenHelpTopic("restore"));
        SaveNotice.Text = "Saving changes restarts RokoRAG if it is running, or starts it if it is stopped.";
        SaveNotice.Visibility = Visibility.Visible;
        SetSetupAction("_Save changes", async () =>
        {
            var resources = fields.Read();
            if (resources == saved) return;
            busy = updating = true;
            Next.IsEnabled = Cancel.IsEnabled = false;
            Heading.Text = "Saving settings";
            SaveNotice.Visibility = Visibility.Collapsed;
            Description.Text = "Keep Setup open while RokoRAG starts and checks its services.";
            Feedback.Text = "";
            var (progress, timer) = ShowProgress("Checking the installed settings…");
            try
            {
                await Task.Run(() => AdvancedConfiguration.ApplyResources(resources, release, reviewedProfile, progress));
                ShowSetupCompletion("Settings saved", $"RokoRAG {release.Version} is ready with your changes.");
            }
            catch (Exception error)
            {
                PresentUpdatePage();
                if (AdvancedConfiguration.Pending) ShowInstalledSetup();
                else
                {
                    Heading.Text = "Settings were not saved";
                    SetSetupAction("_Reload settings", () => { lastFailure = null; ShowInstalledSetup(); return Task.CompletedTask; });
                }
                Description.Text = error.Message;
            }
            finally { busy = updating = false; timer.Stop(); }
        }, enabled: false);
    }

    (string Package, string Key)? replacementInput;

    bool ChooseRestoreSync(string report) => Dispatcher.InvokeAsync(() => Decide("Sync restored locations now?",
        report, "_Sync now", cancelLabel: "_Later")).Task.Unwrap().GetAwaiter().GetResult();

    (string Package, string Key)? SelectRecoveryFiles()
    {
        var package = new Microsoft.Win32.OpenFileDialog { Title = "Select the encrypted RokoRAG backup",
            Filter = "RokoRAG backup (*.tar.age)|*.tar.age" };
        if (package.ShowDialog(this) != true) return null;
        var key = new Microsoft.Win32.OpenFileDialog { Title = "Select the matching private age identity",
            Filter = "Age identity files|*.*" };
        return key.ShowDialog(this) == true ? (package.FileName, key.FileName) : null;
    }

    async Task<bool> ReviewBackup()
    {
        if (busy) return false;
        var selected = replacementInput ?? SelectRecoveryFiles();
        if (!selected.HasValue) return false;
        var (package, key) = selected.Value;
        string destination = File.Exists(SetupInstallation.ProfilePath) ? DeploymentProfile.Read(SetupInstallation.ProfilePath).Storage : storage;
        if (step == 0 && SetupRelease.Active == null && !File.Exists(SetupInstallation.ProfilePath))
        {
            replacementInput = (package, key);
            step = 1;
            Render();
            return true;
        }
        bool enabled = Next.IsEnabled;
        busy = updating = true;
        Fields.IsEnabled = Cancel.IsEnabled = Back.IsEnabled = Next.IsEnabled = false;
        Feedback.Text = "Verifying the recovery release…";
        try
        {
            using var heldPackage = File.Open(package, FileMode.Open, FileAccess.Read, FileShare.Read);
            using var heldIdentity = File.Open(key, FileMode.Open, FileAccess.Read, FileShare.Read);
            var progress = new Progress<string>(message => Feedback.Text = ShowActivity(message));
            var review = await Task.Run(() => BackupReview.Verify(package, key, destination, progress));
            Feedback.Text = $"Backup verified. Created {review["created_at"]}.\nSource installation {review["installation_id"]}.\nPostgreSQL {review["postgres_version"]}.";
            if (SetupRelease.Active == null && !File.Exists(SetupInstallation.ProfilePath))
            {
                if (!await Decide("Restore on this PC?", Feedback.Text + $"\nDestination: {destination}." +
                    "\n\nContinue through Setup to configure storage, Windows file access and the Console. Setup will then recover the database and its original administrator sign-in.", "_Continue setup")) return false;
                BackupReview.RememberReplacement(review);
                replacementInput = (package, key);
                return true;
            }
            if (SetupRelease.Active == SetupRelease.Incoming)
            {
                if (!await Decide("Replace the installed database?", Feedback.Text +
                    $"\n\nSetup will replace the database in {destination}. Changes made after this backup will be lost. Setup will keep a verified rollback copy during recovery.", "_Replace database")) return false;
                updating = true;
                string identity = BackupReview.ReadIdentity(key);
                using var machine = await RequestWindowsApproval("reload the paired Native service for the restored folders");
                string summary = await Task.Run(() => UpgradeCoordinator.RestoreBackup(package, identity, review, progress, ChooseRestoreSync, machine));
                replacementInput = null;
                Feedback.Text = "Backup restored. The Console is ready.\n" + summary;
            }
        }
        catch (Exception error) { Feedback.Text = $"Backup recovery failed. {error.Message}"; return false; }
        finally
        {
            busy = false;
            updating = false;
            Fields.IsEnabled = Back.IsEnabled = Cancel.IsEnabled = true;
            Next.IsEnabled = enabled;
            if (UpgradeCoordinator.Pending?.BackupRestore == true) ShowInstalledSetup();
        }
        return true;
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
        editingInstalledSettings = false;
        SetReviewStatus("");
        SaveNotice.Visibility = Visibility.Collapsed;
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

    void SetSetupAction(string title, Func<Task> action, bool enabled = true)
    {
        primaryAction = action;
        Next.Content = title;
        Next.IsEnabled = enabled;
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
        string details = $"{SetupInstallation.ConsoleUri()}\nInstalled version: {installed?.Version ?? "Earlier evaluation build"}";
        Description.Text = details;
        if (status.Error != null && lastFailure == null) Feedback.Text = status.Error;
        else if (status.Activity != null && status.Stage is not ("ready" or "failed" or "stopped" or "stopping"))
            ShowDeploymentProgress(status);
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
        Heading.Text = status.Stage switch
        {
            "ready" => "Running",
            "stopped" => "Stopped",
            "stopping" => "Stopping",
            "failed" => "Startup failed",
            _ => "Starting"
        };
        Description.Text = "";
        if (SetupInstallation.IsRunning())
        {
            AddButton("Administrator sign-in help", () => OpenHelpTopic("recover"));
            if (status.Stage == "ready")
                AddButton("Recover administrator _sign-in…", async () =>
                {
                    if (busy) return;
                    busy = updating = true;
                    try
                    {
                        using var operation = LockControl();
                        using var broker = await Task.Run(() => new MachineBroker(recoverIdentity: true));
                        await SignInRecovery.Connect(broker);
                        var dialog = new SignInRecovery(broker) { Owner = this };
                        if (dialog.ShowDialog() == true) await OpenConsole();
                    }
                    catch (Win32Exception error) when (error.NativeErrorCode == 1223)
                    { Feedback.Text = "Windows administrator approval was canceled."; }
                    catch (Exception error) { Feedback.Text = error.Message; }
                    finally { busy = updating = false; }
                });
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
        }
        else
            AddButton("_Start RokoRAG", async () =>
            {
                try
                {
                    if (busy) return;
                    busy = true;
                    using var operation = LockControl();
                    if (matchingRelease && !SetupInstallation.HasNative)
                        throw new InvalidOperationException("The Native file service is missing. Choose Repair the Native file service, then start RokoRAG again.");
                    await Task.Run(() => SetupInstallation.Start(new()));
                    await WaitForDeployment(); ShowControl();
                }
                catch (Exception error) { Feedback.Text = error.Message; }
                finally { busy = false; }
            });
        if (matchingRelease) AddButton("Repair the _Native file service", async () =>
        {
            if (busy) return;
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
        Fields.Children.Add(new TextBlock
        {
            Text = details, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 8, 0, 12)
        });
        if (!matchingRelease)
        {
            try
            {
                var target = UpgradeCoordinator.CheckRelease().Target;
                Fields.Children.Add(new TextBlock { Text = $"Update available: {target.Version}" });
                AddButton("Open _Setup", async () => await HandOffToSetup());
            }
            catch (InvalidOperationException) { /* This installed package is not an applicable update. */ }
        }
        AddStatusActions();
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
        if (matchingRelease && installed != null)
        {
            var advancedSettings = new Expander { Header = "Advanced settings" };
            var settings = new StackPanel();
            advancedSettings.Content = settings;
            Fields.Children.Add(advancedSettings);
            AddButton("_Provide an HTTPS certificate…", async () => await ChangeCertificate(installed), settings);
            AddButton("_Let's Encrypt (Cloudflare DNS)…", async () => await ChangeAcme(installed), settings);
            AddButton("_Generate a new evaluation certificate…", async () => await ChangeCertificate(installed, generated: true), settings);
        }
    }

    async Task<bool> RestoreInstallerStop()
    {
        // Recovery can also run inside an update that still owns the wizard.
        bool wasUpdating = updating;
        SetUpdating(true);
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
        finally { SetUpdating(wasUpdating); }
    }

    (IProgress<string>, DispatcherTimer) ShowProgress(string initialActivity)
    {
        WizardScroll.ScrollToTop();
        Fields.Children.Clear();
        var panel = new StackPanel();
        Fields.Children.Add(panel);
        panel.Children.Add(new ProgressBar { IsIndeterminate = true, Height = 7 });
        Feedback.Text = "";
        var line = new DockPanel { Margin = new Thickness(0, 12, 0, 0) };
        var elapsed = new TextBlock { Margin = new Thickness(8, 0, 0, 0) };
        DockPanel.SetDock(elapsed, Dock.Right);
        line.Children.Add(elapsed);
        var detail = new TextBlock { Text = initialActivity, TextWrapping = TextWrapping.Wrap };
        line.Children.Add(detail);
        panel.Children.Add(line);
        var clock = Stopwatch.StartNew();
        void ShowElapsed() => elapsed.Text = $"{(int)clock.Elapsed.TotalMinutes}:{clock.Elapsed.Seconds:00} elapsed";
        var timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
        timer.Tick += (_, _) => ShowElapsed();
        ShowElapsed();
        timer.Start();
        Back.IsEnabled = Cancel.IsEnabled = Next.IsEnabled = false;
        var progress = new Progress<string>(message =>
        {
            if (!timer.IsEnabled) return;
            string heading = ShowActivity(message);
            elapsed.Visibility = migrationElapsed.IsRunning || heading.StartsWith("Pulling ", StringComparison.Ordinal) ? Visibility.Collapsed : Visibility.Visible;
            if (detail.Text == heading) return;
            detail.Text = heading;
            detail.ToolTip = heading;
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
            SetUpdating(true);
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
                    Dispatcher.InvokeAsync(() => RequestWindowsApproval(reason)).Task.Unwrap().GetAwaiter().GetResult(),
                    resources, drives => Dispatcher.Invoke(() => { updateSpace = drives; }),
                    runs => Dispatcher.InvokeAsync(() => Decide("Stop indexing before upgrading?",
                        $"Active indexing runs:\n{runs}\n\nStopped runs stay stopped after the upgrade. You can resume them from Indexing.",
                        "_Stop indexing and upgrade", cancelLabel: "_Go back")).Task.Unwrap().GetAwaiter().GetResult(), resume ? null : reviewedUpdate));
            }
            finally { timer.Stop(); }
            finishedTarget = target;
        }
        catch (OperationCanceledException)
        {
            // Go back returns to the installed-release page with its controls enabled.
        }
        catch (Exception error)
        {
            lastFailure = error.Message;
            imagePreflightDetails = error is ImagePreflightException ? error.InnerException?.ToString() : null;
        }
        finally
        {
            bool incomplete = false;
            try
            {
                if (MaintenanceStop.Pending && UpgradeCoordinator.Pending == null) await RestoreInstallerStop();
                incomplete = finishedTarget != null && lastFailure == null && SetupRelease.Active == null;
                if (incomplete)
                    await Task.Run(() => { address = SetupInstallation.SuggestAddress(); port = SetupInstallation.SuggestPort(); });
            }
            finally { SetUpdating(false); }
            if (finishedTarget == null || lastFailure != null) ShowInstalledSetup();
            else if (incomplete)
            {
                Restore(); Render();
                Feedback.Text = "The incomplete installation was preserved. Review the saved settings to retry.";
            }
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

    static JsonNode? BundleDiagnostic(string? serialized)
    {
        if (serialized == null) return null;
        try { return JsonNode.Parse(serialized); }
        catch (JsonException) { return null; }
    }

    object BuildDiagnostics()
    {
        var wizard = typeof(SetupWindow).Assembly;
        string? dllHash = null;
        try
        {
            using var dll = File.OpenRead(wizard.Location);
            dllHash = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(dll));
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        string? latest = null;
        try
        {
            latest = Microsoft.Win32.Registry.GetValue(@"HKEY_CURRENT_USER\Software\Context B\RokoRAG\Diagnostics",
                "LastBundleLaunch", null) as string;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or System.Security.SecurityException) { }
        return new {
            LaunchingBundle = BundleDiagnostic(launchingBundle), LastBundleLaunch = BundleDiagnostic(latest),
            Wizard = new { ProcessId = Environment.ProcessId, Path = wizard.Location,
                LoadedModuleId = wizard.ManifestModule.ModuleVersionId, InstalledDllSha256 = dllHash }
        };
    }

    string DiagnosticReport()
    {
        var data = new { WindowsBuild = Environment.OSVersion.Version.Build, NativeInstalled = SetupInstallation.HasNative,
            Build = BuildDiagnostics(),
            Opening = CurrentOpening, InstallAttemptOpening = attemptOpening,
            Status = SetupInstallation.CurrentStatus(), SetupScreen = Heading.Text, Error = lastFailure,
            InstallSteps = installSteps.Select(s => new { Utc = s.Time, s.Operation }),
            InstallFailure = installError == null ? null : new {
                Operation = installSteps[^1].Operation,
                Type = installError.GetType().FullName, installError.HResult, installError.StackTrace,
                Cause = installError.InnerException?.GetType().FullName
            },
            ImagePreflightDetails = imagePreflightDetails,
            Update = UpgradeCoordinator.Pending,
            UpdateSpace = updateSpace?.Select(d => d.Report),
            LastIncompleteCandidate = File.Exists(UpgradeCoordinator.LastCandidateStatus)
                ? JsonNode.Parse(File.ReadAllText(UpgradeCoordinator.LastCandidateStatus)) : null };
        return JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true });
    }

    void CopyDiagnostics()
    {
        try
        {
            Clipboard.SetText(DiagnosticReport());
            ConfirmDiagnostics("Diagnostics copied.");
        }
        catch (System.Runtime.InteropServices.ExternalException) { Feedback.Text = "The clipboard is unavailable. Use Save diagnostics."; }
    }

    void SaveDiagnostics()
    {
        var dialog = new Microsoft.Win32.SaveFileDialog { FileName = "rokorag-setup-diagnostics.json", Filter = "JSON files (*.json)|*.json" };
        if (dialog.ShowDialog(this) != true) return;
        try
        {
            File.WriteAllText(dialog.FileName, DiagnosticReport());
            ConfirmDiagnostics("Diagnostics saved.");
        }
        catch (IOException error) { Feedback.Text = error.Message; }
        catch (UnauthorizedAccessException error) { Feedback.Text = error.Message; }
    }

    void ConfirmDiagnostics(string message) =>
        Feedback.Text = step == 7 || lastFailure == null ? message : lastFailure + "\n\n" + message;
}
