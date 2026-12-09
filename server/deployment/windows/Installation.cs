using System.Security.AccessControl;
using System.Diagnostics;
using Process = System.Diagnostics.Process;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Security.Principal;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text.RegularExpressions;

using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;
using System.Text.Json;

namespace RokoRAG.Deploy;

internal sealed partial class Installation(DeploymentProfile profile, string profilePath, string release, string source)
{
    readonly string stateBase = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RokoRAG", "deployments");
    internal string State => Path.Combine(stateBase, profile.Name);
    string Python => PackageLayout.Python(source);

    public static void Write(string path, string text)
    {
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var file = File.Create(temp))
            {
                file.Write(System.Text.Encoding.UTF8.GetBytes(text));
                file.Flush(true);
            }
            File.Move(temp, path, true);
        }
        finally { File.Delete(temp); }
    }

    string Helper(string action, string? input = null)
    {
        if (!File.Exists(Python)) throw new FileNotFoundException("Install the server project's locked Python environment for the shared renderer.", Python);
        var args = new List<string> { "-m", "scripts.deployment.windows_plan", action, profilePath, release, stateBase };
        if (input != null && action is "enroll" or "administrator") args.Add("--installer-input");
        if (action is "prepare" or "administrator")
            foreach (var address in NetworkInterface.GetAllNetworkInterfaces()
                .SelectMany(adapter => adapter.GetIPProperties().UnicastAddresses))
                args.AddRange(["--local-address", address.Address.ToString()]);
        return Commands.Run(Python, args,
            source, input, interactive: input == null && (action is "enroll" or "administrator"));
    }

    public bool ReconcileClaudeSignIn()
    {
        if ((string?)profile.Document["settings"]?["MCP_ENABLED"] != "true")
            throw new InvalidOperationException("Enable Claude in the Windows deployment profile first.");
        return Helper("reconcile-claude-signin") == "ready";
    }

    internal JsonObject Plan() => JsonNode.Parse(Helper("plan"))!.AsObject();

    public void Execute(bool apply, InstallInputs? inputs = null, Action<string>? progress = null, EventWaitHandle? stop = null,
        EventWaitHandle? publish = null, int? maintenancePort = null, Action<string>? activity = null)
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release, "release-manifest.json")))!.AsObject();
        if ((string?)manifest["platform"] != "linux/amd64" || (string?)manifest["artifact"] != "docker")
            throw new InvalidDataException("Select an extracted linux-amd64 RokoRAG application release.");
        var plan = Plan();
        Runtime.Validate(plan);
        var origin = new UriBuilder("https", (string)profile.Document["ingress"]!["hostname"]!, profile.HttpsPort).Uri;
        Console.WriteLine($"{profile.Name}: {plan["services"]!.AsObject().Count} services, Console at {origin}.");
        foreach (var (name, spec) in plan["services"]!.AsObject()) Console.WriteLine($"  {name}: {spec!["image"]}");
        int port = profile.HttpsPort;
        if (port is 8082 or 8443 || plan["services"]!.AsObject()
            .Where(service => service.Key != "traefik")
            .SelectMany(service => service.Value!["ports"]?.AsArray() ?? [])
            .Any(binding => (int?)binding!["published"] == port && (string?)binding["protocol"] == "tcp"))
            throw new InvalidDataException($"HTTPS port {port} conflicts with another service. Set ingress.port in the deployment profile to a different port.");
        if (!apply) return;

        CheckPort(port);

        if (inputs == null && !File.Exists(Path.Combine(State, "identity", "identity.json")) && Console.IsInputRedirected)
            throw new InvalidOperationException("First installation requires an interactive terminal and an available Native pairing.");

        EnsurePrivateState(State);
        using var operation = new FileStream(Path.Combine(State, "apply.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        string storage = Path.Combine(profile.Storage, profile.Name);
        string savedPath = Path.Combine(State, "storage.txt");
        if (File.Exists(savedPath) && !string.Equals(File.ReadAllText(savedPath), storage, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The saved installation uses another WSL storage directory.");
        if (!File.Exists(savedPath)) Write(savedPath, storage);
        var missing = WslcService.GetMissingComponents();
        if (missing.Count != 0) throw new InvalidOperationException($"Missing WSL components: {missing}.");
        progress?.Invoke("pairing");
        Helper("enroll", inputs == null ? null : JsonSerializer.Serialize(new { pairing_code = inputs.PairingCode }));
        inputs?.ClearPairing();
        var prepared = JsonNode.Parse(Helper("prepare"))!.AsObject();
        Directory.CreateDirectory(storage);
        var settings = new SessionSettings(profile.Name, storage) { EnableGpu = profile.UsesGpu, MemorySizeInMB = profile.Memory, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint n) settings.CpuCount = n;
        using var session = new Session(settings);
        session.Start();
        var commands = new Commands(profile.Name);
        string RuntimeHelper(string action, string? argument)
        {
            if (inputs == null || action != "administrator") return Helper(action, argument);
            try { return Helper(action, JsonSerializer.Serialize(new { username = inputs.Username, email = inputs.Email, password = inputs.Password, instance_name = inputs.InstanceName, restoring = inputs.RestoringBackup })); }
            finally { inputs.ClearPassword(); }
        }
        var runtime = new Runtime(profile, session, commands, prepared, State, RuntimeHelper, maintenancePort, activity, inputs?.ReviewedMigration, inputs?.RestoringBackup == true, stop);
        try
        {
            runtime.RemoveDisabledClaudeServices();
            progress?.Invoke("images");
            Acquire(commands, prepared, manifest, activity, stop: stop);
            runtime.CheckAccelerators(activity);
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            runtime.Apply(stage =>
            {
                if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
                progress?.Invoke(stage);
            });
            runtime.RefreshMonitoringLogs();
            progress?.Invoke("ready");
            if (publish != null)
            {
                // The updater commits the release before it lets clients write
                // to the newly migrated database.
                if (WaitHandle.WaitAny([stop!, publish]) == 1)
                {
                    progress?.Invoke("publishing");
                    runtime.PublishIngress();
                    progress?.Invoke("published");
                }
            }
        }
        catch when (stop != null)
        {
            // Failed setup can be retried without rebuilding storage or leaving a
            // half-started session holding the Console port.
            try { runtime.StopAndQuiesce(); commands.Wsl("system", "session", "terminate"); }
            catch (Exception) { /* Cleanup must preserve the original stage failure. */ }
            throw;
        }

        using var terminalStop = new ManualResetEvent(false);
        var stopping = stop ?? terminalStop;
        ConsoleCancelEventHandler onCancel = (_, e) => { e.Cancel = true; terminalStop.Set(); };
        if (stop == null)
        {
            Console.WriteLine("Containers started. The foreground deployment owns this session. Press Ctrl+C to stop it.");
            Console.CancelKeyPress += onCancel;
        }
        try
        {
            Process? exportWorker = null;
            try
            {
                bool failed = false;
                while (!stopping.WaitOne(0))
                {
                    if (exportWorker == null || exportWorker.HasExited)
                    {
                        exportWorker?.Dispose();
                        var worker = new ProcessStartInfo(Python) { WorkingDirectory = source,
                            UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true };
                        foreach (var arg in new[] { "-m", "scripts.deployment.windows_plan", "backup-worker",
                            profilePath, release, stateBase }) worker.ArgumentList.Add(arg);
                        exportWorker = Process.Start(worker);
                    }
                    try
                    {
                        runtime.RefreshMonitoringLogs();
                        if (prepared["services"]!.AsObject().ContainsKey("mcp-claude")) ReconcileClaudeSignIn();
                        failed = false;
                    }
                    catch (InvalidOperationException error)
                    {
                        if (!failed && inputs == null) Console.Error.WriteLine(error.Message);
                        failed = true;
                    }
                    // Let Native acknowledge new Cloudflare settings without a redeploy.
                    if (stopping.WaitOne(TimeSpan.FromSeconds(30))) break;
                }
            }
            finally
            {
                if (exportWorker is { HasExited: false })
                {
                    exportWorker.Kill(entireProcessTree: true);
                    exportWorker.WaitForExit();
                }
                exportWorker?.Dispose();
            }
            if (stop != null)
            {
                progress?.Invoke("stopping");
                // Gracefully flush writes before terminating this installation's session.
                runtime.StopAndQuiesce();
                commands.Wsl("system", "session", "terminate");
            }
        }
        finally { if (stop == null) Console.CancelKeyPress -= onCancel; }
    }

    internal void CheckUpgradeImages(IProgress<string>? progress, bool offline,
        Action<long, long, long>? checkSpace = null, bool estimateOnly = false, string? media = null)
    {
        var plan = Plan();
        Runtime.Validate(plan);
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release, "release-manifest.json")))!.AsObject();
        if (!estimateOnly) VerifyReleaseFiles(release, manifest);
        // The VHDX carries its image cache into the update. If the installer
        // stopped the server, open its session just for image pulls.
        var commands = new Commands(profile.Name);
        var settings = new SessionSettings(profile.Name, Path.Combine(profile.Storage, profile.Name))
        { EnableGpu = profile.UsesGpu, MemorySizeInMB = profile.Memory, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint count) settings.CpuCount = count;
        using var session = offline ? new Session(settings) : null;
        session?.Start();
        try
        {
            Acquire(commands, plan, manifest, progress == null ? null : progress.Report, checkSpace, estimateOnly, media);
        }
        finally { if (session != null) commands.Wsl("system", "session", "terminate"); }
    }

    internal static void VerifyReleaseFiles(string root, JsonObject manifest)
    {
        var files = manifest["files"]?.AsObject();
        if (files is null || files.Count == 0) throw new InvalidDataException("The release is missing file checksums.");
        foreach (var (relative, hash) in files)
        {
            var path = Path.GetFullPath(Path.Combine(root, relative));
            if (!path.StartsWith(Path.TrimEndingDirectorySeparator(root) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("A release file points outside the payload.");
            using var file = File.OpenRead(path);
            if (!string.Equals(Convert.ToHexString(SHA256.HashData(file)), (string?)hash, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException($"Release file failed verification: {relative}.");
        }
    }

    internal void ImportCertificate(string request)
    {
        EnsurePrivateState(State);
        Helper("import-certificate", request);
    }

    internal void GenerateCertificate(string revision)
    {
        EnsurePrivateState(State);
        Helper("generate-certificate", JsonSerializer.Serialize(new { revision }));
    }

    internal string? PrepareCertificate()
    {
        EnsurePrivateState(State);
        Helper("certificate");
        var ca = Path.Combine(State, "ingress", "certificates", (string)profile.Document["ingress"]!["revision"]!, "ca.pem");
        return File.Exists(ca) ? ca : null;
    }

    internal static void CheckPort(int port)
    {
        // Match the Windows side of Traefik's wildcard TCP binding.
        var listener = new TcpListener(IPAddress.Any, port) { ExclusiveAddressUse = true };
        try { listener.Start(); }
        catch (SocketException error)
        {
            throw new InvalidOperationException($"Windows cannot bind HTTPS port {port}. Set ingress.port in the deployment profile to a free TCP port, such as 9443.", error);
        }
        finally { listener.Stop(); }
    }

    internal static void EnsurePrivateState(string path)
    {
        // Enrollment, credentials and state are private to the invoking Windows identity.
        var security = new DirectorySecurity();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new FileSystemAccessRule(WindowsIdentity.GetCurrent().User!, FileSystemRights.FullControl,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        var stateDir = new DirectoryInfo(path);
        if (stateDir.Exists && (stateDir.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException("Installation state must be a local directory.");
        stateDir.Create(security);
        // The existence check caches a missing directory on the first run.
        stateDir.Refresh();
        if ((stateDir.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException("Installation state must be a local directory.");
        stateDir.SetAccessControl(security);
    }

    static string ImageName(string reference) => reference.Split('@')[0].Split('/')[^1].Split(':')[0];

    static void PullRegistryImage(Commands commands, string reference, string heading, Action<string>? activity)
    {
        // The CLI returns registry/TLS errors on stderr. The SDK can collapse
        // the same pull failure into an uninformative COM exception.
        try { commands.Pull(reference, heading, activity); }
        catch (InvalidOperationException error) { throw new ImagePreflightException(reference, error); }
    }

    void Acquire(Commands commands, JsonObject plan, JsonObject manifest, Action<string>? activity,
        Action<long, long, long>? checkSpace = null, bool estimateOnly = false, string? media = null, WaitHandle? stop = null)
    {
        var archive = manifest["imageArchive"];
        var selected = plan["services"]!.AsObject().Select(item => (string)item.Value!["image"]!).Distinct().ToArray();
        if (!estimateOnly && manifest["developmentRegistry"] is JsonObject registry)
            TrustDevelopmentRegistry(commands, release, manifest, registry, selected);
        var bundled = archive?["references"]?.AsArray().Select(item => (string)item!).ToHashSet()
            ?? manifest["images"]!.AsObject().SelectMany(service => service.Value!.AsObject())
                .Select(variant => (string)variant.Value!["reference"]!).ToHashSet();
        foreach (var reference in selected)
            if ((archive == null || !bundled.Contains(reference)) && !Regex.IsMatch(reference, "@sha256:[a-f0-9]{64}$"))
                throw new InvalidDataException($"Registry image must be digest-pinned: {reference}");
        string cachePath = Path.Combine(State, "images.json");
        var cache = File.Exists(cachePath) ? JsonNode.Parse(File.ReadAllText(cachePath))!.AsObject() : new JsonObject();
        var layers = new HashSet<string>();
        var installed = new Dictionary<string, string>();
        string? ImageId(string reference)
        {
            try
            {
                var image = JsonNode.Parse(commands.Wsl("image", "inspect", reference))![0]!;
                if (checkSpace != null && image["RootFS"]?["Layers"] is JsonArray present)
                    foreach (var layer in present) layers.Add((string)layer!);
                return (string?)image["Id"];
            }
            catch (InvalidOperationException) { return null; }
        }
        string? checksum = (string?)archive?["sha256"];
        var verified = new Dictionary<string, string>();
        foreach (string reference in selected)
        {
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            activity?.Invoke($"Checking cached {ImageName(reference)} image");
            string? id = ImageId(reference);
            if (id != null) installed[reference] = id;
            if (id != null && (reference.Contains("@sha256:", StringComparison.Ordinal) ||
                (bundled.Contains(reference) && checksum != null && (string?)cache["archive"] == checksum &&
                (string?)cache["references"]?[reference] == id))) verified[reference] = id;
        }
        if (checkSpace != null)
        {
            var missing = selected.Except(verified.Keys).ToArray();
            var sizes = manifest["images"]!.AsObject().SelectMany(s => s.Value!.AsObject())
                .Select(v => v.Value!).ToLookup(v => (string)v["reference"]!);
            long pulls = missing.Where(r => archive == null || !bundled.Contains(r))
                .Sum(r => (long)sizes[r].First()["sizeBytes"]!);
            long temporary = 0, growth = 0;
            var references = missing.Where(bundled.Contains).ToArray();
            if (archive != null && references.Length > 0)
            {
                // Release-scoped tags change across upgrades. The old tags still
                // identify layers already present on the installed disk.
                if (cache["references"] is JsonObject prior)
                    foreach (var reference in prior.Select(item => item.Key).Except(selected)) ImageId(reference);
                var source = media ?? Path.Combine(release, (string)archive["path"]!);
                var info = JsonNode.Parse(Helper("images", JsonSerializer.Serialize(new
                    { estimate = true, source, references, installed, layers })))!;
                foreach (var (reference, id) in info["verified"]!.AsObject()) verified[reference] = (string)id!;
                temporary = (long)info["temporary"]!;
                growth = (long)info["growth"]!;
            }
            checkSpace(temporary, growth, pulls);
            if (estimateOnly) return;
        }
        if (archive != null && selected.Any(reference => bundled.Contains(reference) && !verified.ContainsKey(reference)))
        {
            // verify_files checked the archive before enrollment. Re-import if a tag no longer
            // resolves to the image ID recorded after loading this archive.
            var relative = (string)archive["path"]!;
            string path = Path.GetFullPath(Path.Combine(release, relative));
            if (!path.StartsWith(Path.TrimEndingDirectorySeparator(release) + Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase) || manifest["files"]?[relative] == null ||
                    (string?)manifest["files"]![relative] != (string?)archive["sha256"])
                throw new InvalidDataException("The image archive must be a checksummed file in the selected release.");
            string filtered = Path.Combine(profile.Storage, profile.Name, $"selected-images-{Guid.NewGuid():N}.tar");
            try
            {
                activity?.Invoke("Loading bundled container images");
                var needed = selected.Where(reference => bundled.Contains(reference) && !verified.ContainsKey(reference));
                Helper("images", System.Text.Json.JsonSerializer.Serialize(new { destination = filtered, references = needed }));
                commands.Wsl("image", "load", "--quiet", "--input", filtered);
            }
            finally { File.Delete(filtered); }
        }
        for (int i = 0; i < selected.Length; i++)
        {
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            string reference = selected[i];
            if (verified.ContainsKey(reference)) continue;
            if (archive == null || !bundled.Contains(reference))
            {
                string heading = $"Pulling {ImageName(reference)} image ({i + 1} of {selected.Length})";
                PullRegistryImage(commands, reference, heading, activity);
            }
            verified[reference] = ImageId(reference) ?? throw new InvalidDataException($"Release image {reference} is missing.");
        }
        var imageIds = new JsonObject();
        foreach (var (reference, id) in verified) imageIds[reference] = id;
        Write(cachePath, new JsonObject { ["archive"] = checksum, ["references"] = imageIds }.ToJsonString());
        foreach (var (_, service) in plan["services"]!.AsObject())
        {
            service!["labels"] ??= new JsonObject();
            service["labels"]!["rokorag.image.id"] = verified[(string)service["image"]!];
        }
    }

    internal static void TrustDevelopmentRegistry(Commands commands, string release, JsonObject manifest, JsonObject registry, string[] references)
    {
        var endpoint = (string?)registry["endpoint"];
        if (endpoint == null || !Regex.IsMatch(endpoint, @"\A[a-z0-9][a-z0-9.-]*:[0-9]{1,5}\z"))
            throw new InvalidDataException("Invalid development registry endpoint.");
        if (!references.Any(reference => reference.StartsWith(endpoint + "/", StringComparison.Ordinal))) return;

        var relative = (string?)registry["certificate"];
        if (string.IsNullOrEmpty(relative))
            throw new InvalidDataException("The development registry certificate is missing.");
        var path = Path.GetFullPath(Path.Combine(release, relative));
        if (!path.StartsWith(Path.TrimEndingDirectorySeparator(release) + Path.DirectorySeparatorChar,
                StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("Invalid development registry certificate path.");
        var contents = File.ReadAllBytes(path);
        if (!string.Equals(Convert.ToHexString(SHA256.HashData(contents)), (string?)manifest["files"]?[relative],
                StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("Development registry certificate checksum mismatch.");
        using var certificate = X509Certificate2.CreateFromPem(System.Text.Encoding.ASCII.GetString(contents));

        // Scope the verified CA to this registry in the installation's WSL session.
        // An existing different certificate is a trust conflict and requires investigation.
        string input = Convert.ToBase64String(System.Text.Encoding.ASCII.GetBytes(certificate.ExportCertificatePem() + "\n"));
        string[] arguments = [
            "system", "session", "run", "/bin/sh", "-c",
            """
            set -eu
            dir=/etc/docker/certs.d/$1
            umask 022
            mkdir -p "$dir"
            tmp=$(mktemp "$dir/.ca.XXXXXX")
            trap 'rm -f "$tmp"' EXIT
            base64 -d > "$tmp"
            if [ -f "$dir/ca.crt" ]; then
                # WSL Containers includes sha256sum but does not ship cmp.
                [ "$(sha256sum < "$tmp")" = "$(sha256sum < "$dir/ca.crt")" ] || { echo "Development registry certificate differs from installed trust." >&2; exit 1; }
            else
                chmod 644 "$tmp"
                mv "$tmp" "$dir/ca.crt"
            fi
            """, "trust-registry", endpoint];

        // A newly opened session can reject the shell launch. Retry only that
        // launch error; a certificate conflict must stop setup immediately.
        for (int attempt = 1; ; attempt++)
        {
            try
            {
                commands.WslWithInput(input, arguments);
                return;
            }
            catch (InvalidOperationException error) when (attempt < 3 &&
                error.Message.Contains("Failed to launch command /bin/sh", StringComparison.OrdinalIgnoreCase) &&
                error.Message.Contains("E_UNEXPECTED", StringComparison.OrdinalIgnoreCase))
            {
                Thread.Sleep(TimeSpan.FromSeconds(attempt));
            }
            catch (InvalidOperationException error)
            {
                throw new InvalidOperationException($"Could not prepare certificate trust for registry {endpoint} " +
                    $"in the WSL session (attempt {attempt}). {error.Message}", error);
            }
        }
    }
}
