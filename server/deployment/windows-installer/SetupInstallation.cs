using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

internal static class SetupInstallation
{
    internal const string Name = "rokorag";
    internal static readonly string Root = MaintenanceStop.Root;
    internal static string ProfilePath => Path.Combine(Root, "deployment.json");
    internal static string StatePath => Path.Combine(Root, "status.json");
    internal static string CompletedPath => Path.Combine(Root, "ready");
    internal static string ResumePath => Path.Combine(Root, "resume.json");
    internal static string Source => PackageLayout.InstalledSource ?? throw new InvalidOperationException("Open the installed copy of RokoRAG Setup.");
    internal static string DefaultStorage => Path.Combine(Path.GetDirectoryName(Root)!, "wsl");

    static string Exe => Environment.ProcessPath!;
    static string StatusEvent => MaintenanceStop.EventName;
    static string PublishEvent => StatusEvent + ".publish";
    static string StableExe => MaintenanceStop.Launcher;
    static string CurrentSid { get { using var user = WindowsIdentity.GetCurrent(); return user.User!.Value; } }
    internal static string Account { get { using var user = WindowsIdentity.GetCurrent(); return user.Name; } }
    internal static bool HasNative => NativeServiceAccount != null;
    internal static string? NativeServiceAccount => (string?)Registry.GetValue(@"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\RokoRAGNativeAgent", "ObjectName", null);

    internal sealed record Opening(string Route, bool ProfilePresent, bool ResumePresent);
    internal sealed record ResumeState(string Account, bool StartAtSignIn, bool CreateLocalAccount, Opening? Opening = null, string? InstanceName = null);
    internal sealed record Status(string Stage, string? Error = null, string? Activity = null, string? ImagePullDetails = null,
        ReadinessEvidence? Readiness = null, Resources? SavedResources = null, MigrationConflict? Migration = null,
        bool? ActiveReleasePresent = null, bool? ReadyMarkerPresent = null, string? GuardRelease = null,
        Dictionary<string, string>? ImageReferences = null, int? WorkerPid = null);
    internal sealed record ReleaseRequirements(string WslMinimumVersion, string DotNetMinimumVersion,
        string? InstallerVersion, string? UpgradeFrom, string? UpgradeFromId);

    internal static ReleaseRequirements Requirements(string directory) =>
        JsonSerializer.Deserialize<ReleaseRequirements>(File.ReadAllText(Path.Combine(directory, "installer-manifest.json")))
            ?? throw new InvalidDataException("The installer runtime requirements are missing.");

    internal static Version WslMinimum()
    {
        return Version.Parse(Requirements(AppContext.BaseDirectory).WslMinimumVersion);
    }

    internal static Installation Open(string? payload = null)
    {
        var profile = DeploymentProfile.Read(ProfilePath);
        var selected = payload ?? Source;
        return new Installation(profile, ProfilePath, selected, selected);
    }

    internal static void CreateProfile(string address, int port, string storage, Resources resources)
    {
        Installation.EnsurePrivateState(Root);
        var template = JsonNode.Parse(File.ReadAllText(Path.Combine(Source, "deployment", "swarm", "development.json")))!.AsObject();
        var target = OpenStatePath();
        foreach (string name in new[] { "storage.vhdx", "swap.vhdx" })
        {
            string path = Path.Combine(storage, Name, name);
            DeploymentUninstall.CheckPath(path);
            if (File.Exists(path) || Directory.Exists(path))
                throw new IOException($"Existing deployment disk at {path}. Review its ownership before starting a new installation.");
        }
        DeploymentUninstall.ClearInactiveState(target);
        resources.ApplySettings(template["settings"]!.AsObject());
        DeploymentProfile.Create(ProfilePath, template, Source, Name, address, port, storage, resources.Memory, resources.Cpus, resources.PostgresMiB, embeddingMiB: resources.EmbeddingMiB);
    }

    static string OpenStatePath() => Path.Combine(Path.GetDirectoryName(Root)!, "deployments", Name);

    internal static bool CanTuneDraft()
    {
        if (IsRunning() || File.Exists(CompletedPath) || File.Exists(Path.Combine(OpenStatePath(), "storage.txt"))) return false;
        if (!File.Exists(ProfilePath)) return true;
        var profile = DeploymentProfile.Read(ProfilePath);
        return !File.Exists(Path.Combine(profile.Storage, profile.Name, "storage.vhdx"));
    }

    internal sealed record Resources(uint Memory, uint? Cpus, string DoclingGpu, string FastEmbedGpu,
        int Pipelines = 4, int Parsing = 2, int Embedding = 2, bool InstallAudio = false, uint? PostgresMiB = null, bool Monitoring = true, uint EmbeddingMiB = PostgresMemory.DefaultEmbeddingMiB)
    {
        internal PostgresMemory Budget => PostgresMemory.Size(Memory, Pipelines, Parsing, Embedding,
            DoclingGpu.Length > 0, FastEmbedGpu.Length > 0, InstallAudio, Monitoring, embeddingBudget: EmbeddingMiB);
        internal uint SelectedPostgresMiB => PostgresMiB ?? Budget.Suggested;

        internal static Resources FromProfile(DeploymentProfile profile)
        {
            var settings = profile.Document["settings"]!;
            // Preserve the renderer defaults for fields omitted by older profiles.
            int Count(string key, int fallback) => settings[key] is { } value ? int.Parse((string)value!) : fallback;
            return new(profile.Memory, profile.Cpus, profile.GpuFor("docling") ?? "", profile.GpuFor("fastembed") ?? "",
                Count("PIPELINE_QUEUE_COUNT", 4), Count("PARSING_CONCURRENCY", 1), Count("EMBEDDING_CONCURRENCY", 1),
                (string?)settings["DOCLING_AUDIO_ENABLED"] == "true", (bool?)profile.Document["wsl_containers"]?["postgres_memory_auto"] == true
                    ? null : (uint?)profile.Document["wsl_containers"]?["postgres_memory_mib"],
                (bool?)profile.Document["observability"] ?? true, DeploymentProfile.DatabaseMemory(profile.Document).EmbeddingBudget);
        }

        internal void ApplySettings(JsonObject settings)
        {
            settings["DOCLING_AUDIO_ENABLED"] = InstallAudio ? "true" : "false";
            settings["DOCLING_GPU_UUID"] = DoclingGpu;
            settings["FASTEMBED_GPU_UUID"] = FastEmbedGpu;
            settings["PIPELINE_QUEUE_COUNT"] = Pipelines.ToString();
            settings["PARSING_CONCURRENCY"] = Parsing.ToString();
            settings["EMBEDDING_CONCURRENCY"] = Embedding.ToString();
        }

        internal void Apply(JsonObject document, bool diskEstimate = false)
        {
            var wsl = document["wsl_containers"]!.AsObject();
            if (diskEstimate)
            {
                // Image selection is needed before the operator can edit an undersized profile.
                wsl.Remove("postgres_memory_auto");
                wsl.Remove("postgres_memory_mib");
                wsl.Remove("postgres_memory_sizing_version");
            }
            else
            {
                if (EmbeddingMiB > Memory) throw new InvalidDataException("Embedding budget exceeds WSL memory.");
                if (!Budget.Allows(SelectedPostgresMiB))
                    throw new InvalidDataException($"Enter a PostgreSQL budget from {PostgresMemory.ContainerMinimumMiB} through {Memory} MiB.");
                wsl["embedding_memory_mib"] = EmbeddingMiB;
                wsl["postgres_memory_auto"] = PostgresMiB == null;
                wsl["postgres_memory_sizing_version"] = PostgresMemory.SizingVersion;
                wsl["postgres_memory_mib"] = SelectedPostgresMiB;
            }
            wsl["memory_mb"] = Memory;
            if (Cpus.HasValue) wsl["cpu_count"] = Cpus.Value;
            else wsl.Remove("cpu_count");
            ApplySettings(document["settings"]!.AsObject());
        }
    }

    internal static void SaveDraftResources(Resources resources, string storage)
    {
        if (!CanTuneDraft()) return;
        // A previous attempt may already have saved pairing or HTTPS choices.
        var profile = DeploymentProfile.Read(ProfilePath);
        resources.Apply(profile.Document);
        profile.Document["wsl_containers"]!["storage_path"] = storage;
        Installation.Write(ProfilePath, profile.Document.ToJsonString());
    }

    internal static void ValidateAddress(string address)
    {
        if (Uri.CheckHostName(address) is not (UriHostNameType.Dns or UriHostNameType.IPv4) || address.EndsWith('.'))
            throw new InvalidOperationException("Enter a hostname or IPv4 address, without https://, a port, or a path.");
        var local = NetworkInterface.GetAllNetworkInterfaces()
            .SelectMany(network => network.GetIPProperties().UnicastAddresses).Select(item => item.Address).ToHashSet();
        IPAddress[] values;
        try { values = Dns.GetHostAddresses(address); }
        catch (System.Net.Sockets.SocketException) { throw new InvalidOperationException("This address does not resolve. Choose this PC’s address or ask your network administrator."); }
        if (!values.Any(value => value.AddressFamily == System.Net.Sockets.AddressFamily.InterNetwork) ||
            values.Any(value => !IPAddress.IsLoopback(value) && !local.Contains(value)))
            throw new InvalidOperationException("Choose an address that resolves to this PC.");
    }

    internal static string SuggestAddress()
    {
        var address = Dns.GetHostName().ToLowerInvariant();
        try { ValidateAddress(address); return address; }
        catch (InvalidOperationException) { return "127.0.0.1"; }
    }

    internal static int SuggestPort()
    {
        foreach (var port in new[] { 443, 9443, 10443 })
            try { Installation.CheckPort(port); return port; } catch (InvalidOperationException) { }
        return 9443;
    }

    internal static string? WslProblem()
    {
        var cli = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL", "wslc.exe");
        return CheckWsl(cli, WslMinimum(), File.Exists,
            () => Commands.Run(Path.Combine(Environment.SystemDirectory, "wsl.exe"), ["--version"]),
            () => Microsoft.WSL.Containers.WslcService.GetMissingComponents());
    }

    internal static string? CheckWsl(string cli, Version minimum, Func<string, bool> exists,
        Func<string> readVersion, Func<IReadOnlyList<Microsoft.WSL.Containers.Component>> missingComponents)
    {
        // The inbox wsl.exe can prompt to update instead of reporting a version.
        // Without the Containers CLI we already know the WSL package needs attention.
        if (!exists(cli)) return $"The WSL Containers command is missing from {cli}. Setup requires WSL {minimum} or later.";
        string report;
        // Redirected wsl.exe output may be UTF-16. Match the first numeric version
        // independently of the localized label, before kernel and Windows versions.
        try { report = readVersion().Replace("\0", "").TrimStart('\uFEFF'); }
        catch (Exception error) when (error is InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            return $"Could not run wsl.exe --version. {error.Message}";
        }
        var version = System.Text.RegularExpressions.Regex.Match(report, @"\d+\.\d+\.\d+(?:\.\d+)?").Value;
        if (!Version.TryParse(version, out var current)) return "Setup could not read a WSL version from wsl.exe --version.";
        if (current < minimum) return $"Windows reports WSL {current}. Setup requires WSL {minimum} or later.";
        var missing = missingComponents();
        if (missing.Count == 0) return null;
        return $"WSL {current} is installed. The WSL Containers SDK reports missing components: {string.Join(", ", missing)}.";
    }


    internal static void CheckSessionName()
    {
        var wslc = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL", "wslc.exe");
        var sessions = Commands.Run(wslc, ["system", "session", "list"]);
        if (System.Text.RegularExpressions.Regex.IsMatch(sessions, @"(?m)^[ \t]*\d+[ \t]+\d+[ \t]+rokorag[ \t\r]*$"))
            throw new InvalidOperationException("An active RokoRAG session already uses this name. Close that installation using its own launcher before trying again.");
    }

    internal static void SaveResume(ResumeState state)
    {
        Installation.EnsurePrivateState(Root);
        Installation.Write(ResumePath, JsonSerializer.Serialize(state));
    }

    const string ProductKey = @"Software\Context B\RokoRAG";

    [StructLayout(LayoutKind.Sequential)]
    struct BootEnvironment
    {
        public Guid BootIdentifier;
        public uint FirmwareType;
        public ulong BootFlags;
    }

    [DllImport("ntdll.dll")]
    static extern int NtQuerySystemInformation(int informationClass, out BootEnvironment environment,
        int length, out int returned);

    internal static Guid CurrentBoot()
    {
        // SystemBootEnvironmentInformation (90) identifies this Windows boot,
        // independent of user logons, wall clock adjustments and wizard restarts.
        const int systemBootEnvironmentInformation = 90;
        int status = NtQuerySystemInformation(systemBootEnvironmentInformation, out var boot,
            Marshal.SizeOf<BootEnvironment>(), out _);
        if (status < 0 || boot.BootIdentifier == Guid.Empty)
            throw new IOException($"Setup could not verify the Windows boot identifier (0x{status:X8}).");
        return boot.BootIdentifier;
    }

    internal static (string? Mode, bool Rebooted) RestartStatus(RegistryKey user)
    {
        using var product = user.OpenSubKey(ProductKey);
        if (product?.GetValue("PendingWslRestart") is not string saved) return (null, false);
        string[] parts = saved.Split(' ', 2);
        if (parts.Length != 2 || !Guid.TryParse(parts[0], out var boot) || !ElevatedLaunch.PrerequisiteResume(parts[1]))
            return (null, false);
        return (parts[1], boot != CurrentBoot());
    }

    internal static void CompleteRestart(RegistryKey user)
    {
        using var product = user.OpenSubKey(ProductKey, writable: true);
        product?.DeleteValue("PendingWslRestart", false);
    }

    internal static void ResumeAtSignIn(RegistryKey user, bool advanced, bool restoreBackup)
    {
        string mode = restoreBackup ? "--resume-prerequisites-restore" : advanced ? "--resume-prerequisites-advanced" : "--resume-prerequisites";
        // RunOnce can be consumed by signing out and back in without a reboot.
        // Keep the original boot and navigation mode together across sign-ins.
        using var product = user.CreateSubKey(ProductKey);
        product.SetValue("PendingWslRestart", $"{CurrentBoot():D} {mode}");
        using var run = user.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce");
        run.SetValue("RokoRAGSetup", $"\"{Exe}\" {mode}");
    }

    internal static void SetStartAtSignIn(bool enable)
    {
        // InteractiveToken starts as the evaluator and stores no Windows password.
        var type = Type.GetTypeFromProgID("Schedule.Service", true)!;
        dynamic scheduler = Activator.CreateInstance(type)!;
        scheduler.Connect();
        dynamic folder = scheduler.GetFolder("\\");
        string taskName = $"RokoRAG Start ({CurrentSid})";
        const string description = "RokoRAG installer: start the evaluation installation at sign-in";
        dynamic? existing = null;
        try { existing = folder.GetTask(taskName); }
        // Task Scheduler may surface a missing optional task as either a COM
        // or a mapped file-not-found exception when uninstall disables startup.
        catch (Exception error) when (error.HResult == unchecked((int)0x80070002)) { }
        if (existing is not null && (string)existing.Definition.RegistrationInfo.Description != description)
            throw new InvalidOperationException("Another application owns the RokoRAG sign-in task name.");
        if (!enable)
        {
            if (existing is not null) folder.DeleteTask(taskName, 0);
            return;
        }
        dynamic task = scheduler.NewTask(0);
        task.RegistrationInfo.Description = description;
        task.Principal.UserId = CurrentSid;
        task.Principal.LogonType = 3;
        task.Principal.RunLevel = 0;
        task.Settings.DisallowStartIfOnBatteries = false;
        task.Settings.StopIfGoingOnBatteries = false;
        task.Triggers.Create(9).UserId = CurrentSid;
        dynamic action = task.Actions.Create(0);
        action.Path = StableExe;
        action.Arguments = "--start";
        folder.RegisterTaskDefinition(taskName, task, 6, CurrentSid, null, 3, null);
    }

    internal static bool IsRunning()
    {
        using var existing = EventWaitHandle.TryOpenExisting(StatusEvent, out var handle) ? handle : null;
        return existing != null;
    }

    internal static Status CurrentStatus()
    {
        if (!File.Exists(StatePath)) return new("stopped");
        // The host publishes a complete status snapshot by replacing the file during polling.
        using var stream = new FileStream(StatePath, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        var status = JsonSerializer.Deserialize<Status>(stream) ?? new("stopped");
        return status.Stage is not ("failed" or "queued") && !IsRunning() ? new("stopped") : status;
    }

    internal static void Start(InstallInputs inputs, SetupRelease? release = null, bool maintenance = false)
    {
        if (!File.Exists(ProfilePath) || IsRunning()) return;
        // A scheduled start may fire after an interrupted update. Only its
        // coordinator can launch a host until the transaction is resolved.
        using var startLock = new FileStream(Path.Combine(Root, "start.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        if (release == null && (BackupReview.PendingReplacement != null || UpgradeCoordinator.Pending != null || AdvancedConfiguration.Pending || MaintenanceStop.Pending)) return;
        if (IsRunning()) return;
        var selected = release ?? SetupRelease.Active ??
            (!File.Exists(CompletedPath) ? SetupRelease.Incoming.Stage() :
                throw new InvalidOperationException("Open the installer that created this deployment to start it."));
        selected.Verify();
        var arguments = new ProcessStartInfo(selected.Executable, maintenance ? "--run-upgrade-host" : "--run-host")
        {
            UseShellExecute = false, RedirectStandardInput = true, CreateNoWindow = true
        };
        Installation.Write(StatePath, JsonSerializer.Serialize(new Status("queued")));
        try
        {
            using var process = Process.Start(arguments) ?? throw new InvalidOperationException("Could not start RokoRAG.");
            using var input = process.StandardInput;
            input.Write(JsonSerializer.Serialize(inputs));
        }
        catch
        {
            Installation.Write(StatePath, JsonSerializer.Serialize(new Status("failed", "Windows could not start the RokoRAG background process.")));
            throw;
        }
    }

    internal static void Stop()
    {
        if (!EventWaitHandle.TryOpenExisting(StatusEvent, out var handle)) return;
        using (handle) handle.Set();
    }

    internal static void Publish()
    {
        using var publish = EventWaitHandle.OpenExisting(PublishEvent);
        publish.Set();
    }

    internal static int RunHost(InstallInputs inputs, bool maintenance)
    {
        if (new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator)) return 1;
        using var stop = new EventWaitHandle(false, EventResetMode.ManualReset, StatusEvent, out bool owner);
        if (!owner) return 0;
        var security = new System.Security.AccessControl.EventWaitHandleSecurity();
        foreach (var sid in new[] { WindowsIdentity.GetCurrent().User!, new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null) })
            security.AddAccessRule(new System.Security.AccessControl.EventWaitHandleAccessRule(sid,
                System.Security.AccessControl.EventWaitHandleRights.FullControl, System.Security.AccessControl.AccessControlType.Allow));
        using var uninstall = EventWaitHandleAcl.Create(false, EventResetMode.ManualReset,
            @"Global\RokoRAG." + CurrentSid + ".uninstall", out _, security);
        var transaction = UpgradeCoordinator.Pending;
        if (!maintenance && transaction is { BackupRestore: true, Phase: not ("committed" or "restored") }) return 1;
        if (maintenance && (transaction?.Phase != "candidate" || transaction.To != SetupRelease.Incoming.Id)) return 1;
        inputs.RestoringBackup = maintenance && transaction!.BackupRestore;
        inputs.ReviewedMigration = maintenance ? transaction!.ReviewedMigration : null;
        using var publish = maintenance ? new EventWaitHandle(false, EventResetMode.ManualReset, PublishEvent) : null;
        // An already-running wizard may have installed WSL since its PATH was read.
        var wslDirectory = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "WSL");
        Environment.SetEnvironmentVariable("PATH", wslDirectory + ";" + Environment.GetEnvironmentVariable("PATH"));
        string stage = "starting";
        string? activity = null;
        Installation? installation = null;
        var stopWait = ThreadPool.RegisterWaitForSingleObject(uninstall, (_, _) =>
        {
            try { stop.Set(); } catch (ObjectDisposedException) { /* The host has already exited. */ }
        }, null, Timeout.Infinite, true);
        void Set(string value, string? error = null, string? imagePullDetails = null) =>
            Installation.Write(StatePath, JsonSerializer.Serialize(new Status(value, error, activity, imagePullDetails,
                ImageReferences: installation?.ImageReferences, WorkerPid: Environment.ProcessId)));
        Set(stage);
        try
        {
            int? maintenancePort = maintenance ? AllocateProbePort(ConsoleUri().Port) : null;
            installation = Open(Source);
            // Only an unfinished fresh install may replace its provisional
            // selection. Maintenance and rollback must reuse the reviewed images.
            Dictionary<string, string>? freshSources = null;
            if (!maintenance && transaction == null && !File.Exists(CompletedPath) && SetupRelease.Active == null)
            {
                using var sources = Registry.CurrentUser.OpenSubKey(
                    @"Software\Context B\RokoRAG\ImageSources\" + SetupRelease.Incoming.Version);
                freshSources = RokoRAG.Bootstrap.InstallerImageSources.ForAttempt(sources, Environment.GetEnvironmentVariable);
            }
            installation.Execute(true, inputs, value =>
            {
                // Serialize leaving an interruptible stage with the installer's final
                // check. A stop accepted during image pulls must precede database work.
                using (MaintenanceStop.StageLock())
                {
                    activity = null;
                    stage = value is "ready" or "published" ? "verifying" : value;
                    Set(stage);
                    if (value == "database" && stop.WaitOne(0)) throw new OperationCanceledException();
                }
                if (value == "ready" && maintenance)
                {
                    CheckConsole(maintenancePort).GetAwaiter().GetResult();
                    Set("candidate-ready");
                    return;
                }
                if (value is not ("ready" or "published")) return;
                CheckConsole().GetAwaiter().GetResult();
                string? startupWarning = null;
                if (!File.Exists(CompletedPath) && File.Exists(ResumePath))
                {
                    try
                    {
                        var resume = JsonSerializer.Deserialize<ResumeState>(File.ReadAllText(ResumePath));
                        if (resume?.StartAtSignIn == true) SetStartAtSignIn(true);
                    }
                    catch (Exception)
                    {
                        startupWarning = "Windows could not enable automatic start. You can start RokoRAG from Control.";
                    }
                }
                if (SetupRelease.Active == null) SetupRelease.Incoming.Activate();
                Installation.Write(CompletedPath, "ready");
                Set("ready", startupWarning);
                stage = "ready";
            }, stop, publish, maintenancePort, detail => { activity = detail; Set(stage); }, freshSources);
            Set("stopped");
            return 0;
        }
        catch (OperationCanceledException) when (stop.WaitOne(0))
        {
            Set("stopped");
            return 0;
        }
        catch (Exception error)
        {
            if (error is DatabaseIdentityFailure or AcmeFailure)
            {
                Set("failed", error.Message);
                return 1;
            }
            if (error is MigrationReviewRequired guard)
            {
                Installation.Write(StatePath, JsonSerializer.Serialize(new Status("failed", guard.Message, "Checking the saved database migration",
                    Migration: guard.Conflict, ActiveReleasePresent: SetupRelease.Active != null,
                    ReadyMarkerPresent: File.Exists(CompletedPath), GuardRelease: SetupRelease.Incoming.Id,
                    ImageReferences: installation?.ImageReferences)));
                return 1;
            }
            if (error is ReadinessFailure readiness)
            {
                SaveReadinessFailure(StatePath, ProfilePath, activity, readiness, installation?.ImageReferences);
                return 1;
            }
            if (error is ImagePreflightException pull)
            {
                Set("failed", $"Setup stopped at {activity ?? stage}. {pull.Message}", $"{pull.Reference}\n{pull.InnerException?.Message}");
                return 1;
            }
            var message = stage is "pairing" or "administrator" ? "Check the supplied settings and retry from Windows Setup."
                : error is System.Net.Http.HttpRequestException ? "Check address resolution and Windows certificate trust, then retry."
                : "Check Windows prerequisites, network connectivity, and the selected storage drive, then retry.";
            Set("failed", $"Setup stopped at {activity ?? stage}. {message} ({error.GetType().Name})");
            return 1;
        }
        finally { stopWait.Unregister(null); }
    }

    internal static void SaveReadinessFailure(string statePath, string profilePath, string? activity, ReadinessFailure failure,
        Dictionary<string, string>? imageReferences = null)
    {
        Resources? saved = null;
        try { saved = Resources.FromProfile(DeploymentProfile.Read(profilePath)); }
        catch (Exception) { /* The captured session evidence survives an unreadable profile. */ }
        string message = failure.Message;
        if (failure.Evidence.Container.EndsWith("-one-time-signoz-schema-migrator") && failure.Evidence.LogExcerpt is string logs)
            message += $" Recent container logs: {logs}";
        Installation.Write(statePath, JsonSerializer.Serialize(new Status("failed", message, activity,
            Readiness: failure.Evidence, SavedResources: saved, ImageReferences: imageReferences)));
    }

    internal static Uri ConsoleUri()
    {
        var profile = DeploymentProfile.Read(ProfilePath);
        return new UriBuilder("https", (string)profile.Document["ingress"]!["hostname"]!, profile.HttpsPort).Uri;
    }

    static int AllocateProbePort(int consolePort)
    {
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        try
        {
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            if (port == consolePort) throw new IOException("Setup could not reserve a separate maintenance port. Retry the update.");
            return port;
        }
        finally { listener.Stop(); }
    }

    internal static async Task CheckConsole(int? loopbackPort = null)
    {
        var address = ConsoleUri();
        ValidateAddress(address.Host);
        using var handler = new SocketsHttpHandler { AllowAutoRedirect = false, UseProxy = false };
        // This is a same-PC readiness check. Keep the selected DNS name for
        // TLS and HTTP, and avoid routing through a different local adapter on
        // machines where the hostname resolves to several addresses.
        handler.ConnectCallback = async (context, cancellation) =>
        {
            var socket = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            try
            {
                await socket.ConnectAsync(IPAddress.Loopback, loopbackPort ?? context.DnsEndPoint.Port, cancellation).ConfigureAwait(false);
                return new NetworkStream(socket, ownsSocket: true);
            }
            catch { socket.Dispose(); throw; }
        };
        using var client = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(15) };
        var current = address;
        for (int redirect = 0; redirect < 8; redirect++)
        {
            // The WPF startup dispatcher synchronously waits for the host.
            // Readiness must complete independently of that dispatcher.
            using var response = await client.GetAsync(current).ConfigureAwait(false);
            if (response.IsSuccessStatusCode)
            {
                var text = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                if (text.Contains("Sign in to RokoRAG", StringComparison.OrdinalIgnoreCase) ||
                    text.Contains("/protocol/openid-connect/", StringComparison.OrdinalIgnoreCase)) return;
                break;
            }
            if ((int)response.StatusCode is not (>= 300 and < 400) || response.Headers.Location is not Uri location) break;
            current = new Uri(current, location);
            if (current.Scheme != address.Scheme || current.Host != address.Host || current.Port != address.Port) break;
        }
        throw new System.Net.Http.HttpRequestException("The Console sign-in page is not ready at the selected address.");
    }

    internal static bool IsTrusted(X509Certificate2 certificate)
    {
        using var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadOnly);
        return store.Certificates.Find(X509FindType.FindByThumbprint, certificate.Thumbprint, false).Count > 0;
    }

    internal static void Trust(X509Certificate2 certificate)
    {
        if (IsTrusted(certificate)) return;
        // Each marker identifies a certificate this installation added, including
        // previous certificates after rotation. Never remove pre-existing trust.
        string markers = Path.Combine(Root, "added-trust");
        Directory.CreateDirectory(markers);
        Installation.Write(Path.Combine(markers, certificate.Thumbprint), "");
        using var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadWrite);
        store.Add(certificate);
        if (!IsTrusted(certificate)) throw new InvalidOperationException("Windows did not trust the certificate. Review local policy or try again.");
    }

    internal static void RemoveAddedTrust()
    {
        string markers = Path.Combine(Root, "added-trust");
        DeploymentUninstall.CheckPath(markers);
        if (!Directory.Exists(markers)) return;
        using var store = new X509Store(StoreName.Root, StoreLocation.CurrentUser);
        store.Open(OpenFlags.ReadWrite);
        foreach (string marker in Directory.GetFiles(markers))
        {
            DeploymentUninstall.CheckPath(marker);
            string thumbprint = Path.GetFileName(marker);
            if (thumbprint.Length != 40 || !thumbprint.All(Uri.IsHexDigit))
                throw new IOException($"Invalid certificate ownership record: {marker}");
            foreach (var certificate in store.Certificates.Find(X509FindType.FindByThumbprint, thumbprint, false))
                store.Remove(certificate);
            if (store.Certificates.Find(X509FindType.FindByThumbprint, thumbprint, false).Count != 0)
                throw new IOException($"Could not remove CurrentUser root certificate {thumbprint}.");
            File.Delete(marker);
        }
        Directory.Delete(markers);
    }
}
