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
    internal Dictionary<string, string>? ImageReferences { get; private set; }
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
            // Windows can briefly deny replacement of an open destination even when
            // the status reader grants delete sharing. Retry the completed snapshot
            // for up to one second so a routine UI poll cannot fail the worker.
            var statusSnapshot = Path.GetFileName(path).Equals("status.json", StringComparison.OrdinalIgnoreCase);
            var wait = Stopwatch.StartNew();
            while (true)
            {
                try { File.Move(temp, path, true); break; }
                catch (Exception error) when (statusSnapshot && (error is IOException or UnauthorizedAccessException) &&
                    (error.HResult & 0xffff) is (5 or 32 or 33) && wait.Elapsed < TimeSpan.FromSeconds(1))
                {
                    Thread.Sleep(25);
                }
            }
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
        EventWaitHandle? publish = null, int? maintenancePort = null, Action<string>? activity = null,
        Dictionary<string, string>? freshSources = null)
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release, "release-manifest.json")))!.AsObject();
        if ((string?)manifest["platform"] != "linux/amd64" || (string?)manifest["artifact"] != "docker")
            throw new InvalidDataException("Select an extracted linux-amd64 RokoRAG application release.");
        if (apply && freshSources != null) Helper("refresh-image-sources", JsonSerializer.Serialize(freshSources));
        else if (apply) Helper("capture-image-sources");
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
        // Record the actual pull plan before acquisition, including services that use cached images.
        ImageReferences = prepared["services"]!.AsObject().ToDictionary(item => item.Key, item => (string)item.Value!["image"]!);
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
            AcquireRegistryImages(commands, prepared, manifest, activity, stop: stop);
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
        Action<int, long>? checkSpace = null, bool estimateOnly = false, JsonObject? targetPlan = null,
        IReadOnlySet<string>? installedImages = null, bool stagedAndVerified = false, IReadOnlyDictionary<string, string>? reviewedReferences = null)
    {
        if (!estimateOnly) Helper("capture-image-sources");
        var plan = targetPlan?.DeepClone().AsObject() ?? Plan();
        Runtime.Validate(plan);
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release, "release-manifest.json")))!.AsObject();
        if (reviewedReferences != null)
        {
            var services = plan["services"]!.AsObject();
            if (services.Count != reviewedReferences.Count || services.Any(service =>
                !reviewedReferences.TryGetValue(service.Key, out var reference) || reference != (string?)service.Value!["image"]))
                throw new InvalidOperationException("The release image selection changed. Review the update again.");
        }
        if (!estimateOnly && !stagedAndVerified) VerifyReleaseFiles(release, manifest);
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
            if (installedImages is { Count: > 0 })
            {
                // A pruned cache must still be repaired before taking the running release offline.
                // One guest inventory covers every unchanged service, including shared images.
                string inventory = commands.Wsl("system", "session", "run", "docker", "image", "ls",
                    "--digests", "--no-trunc", "--format", "{{.Repository}}@{{.Digest}}");
                ScopeUpgradeImages(plan["services"]!.AsObject(), installedImages,
                    inventory.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries).ToHashSet());
            }
            AcquireRegistryImages(commands, plan, manifest, progress == null ? null : progress.Report, checkSpace, estimateOnly);
        }
        finally { if (session != null) commands.Wsl("system", "session", "terminate"); }
    }

    internal static void ScopeUpgradeImages(JsonObject services, IReadOnlySet<string> installed, IReadOnlySet<string> cached)
    {
        foreach (var (name, spec) in services.ToArray())
        {
            string reference = (string)spec!["image"]!;
            if (!installed.Contains(reference)) continue;
            // Docker lists official Hub repositories by their familiar name.
            var separator = reference.IndexOf('@');
            if (separator <= 0) continue;
            string repository = reference[..separator];
            int tag = repository.LastIndexOf(':');
            if (tag > repository.LastIndexOf('/')) repository = repository[..tag];
            string canonical = repository + reference[separator..];
            string familiar = canonical.StartsWith("docker.io/library/", StringComparison.Ordinal)
                ? canonical["docker.io/library/".Length..] : canonical.StartsWith("docker.io/", StringComparison.Ordinal)
                    ? canonical["docker.io/".Length..] : canonical;
            if (cached.Contains(canonical) || cached.Contains(familiar)) services.Remove(name);
        }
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

    internal static void AcquireRegistryImages(Commands commands, JsonObject plan, JsonObject manifest, Action<string>? activity,
        Action<int, long>? checkSpace = null, bool estimateOnly = false, WaitHandle? stop = null)
    {
        if ((string?)manifest["imageDelivery"] != "registry-v1" || manifest["imageArchive"] != null)
            throw new InvalidDataException("This installer requires a registry-based release.");
        var selected = plan["services"]!.AsObject().Select(item => (string)item.Value!["image"]!).Distinct().ToArray();
        foreach (string reference in selected) ValidateRegistryReference(reference);
        string? Inspect(string reference, bool justPulled = false)
        {
            try
            {
                var image = JsonNode.Parse(commands.Wsl("image", "inspect", reference))![0]!;
                if ((string?)image["Os"] != "linux" || (string?)image["Architecture"] != "amd64") return null;
                var digest = reference.Split('@')[1];
                bool bound = (string?)image["Descriptor"]?["digest"] == digest ||
                    image["RepoDigests"] is JsonArray names && names.Any(n => ((string?)n)?.Split('@').Last() == digest);
                return bound || justPulled ? (string?)image["Id"] : null;
            }
            catch (InvalidOperationException) { return null; }
        }
        // A warm session can resolve every requested image in one engine call.
        // If any reference is missing, individual lookup preserves mirror fallback and pull diagnostics.
        var warm = new Dictionary<string, string>();
        if (selected.Length > 1)
        {
            const string projection = "{{.Os}} {{.Architecture}} {{.Id}} {{json .RepoDigests}}";
            try
            {
                var rows = commands.Wsl(["system", "session", "run", "docker", "image", "inspect",
                    "--format", projection, "--", .. selected]).Split('\n', StringSplitOptions.TrimEntries);
                if (rows.Length == selected.Length)
                    for (int i = 0; i < rows.Length; i++)
                    {
                        var fields = rows[i].Split(' ', 4);
                        if (fields.Length == 4 && fields[0] == "linux" && fields[1] == "amd64" &&
                            JsonNode.Parse(fields[3]) is JsonArray aliases &&
                            aliases.Any(alias => ((string?)alias)?.Split('@').Last() == selected[i].Split('@').Last()))
                            warm[selected[i]] = fields[2];
                    }
            }
            catch (InvalidOperationException) { /* A partially cached release needs per-reference lookup. */ }
        }
        var images = ResolveRegistryImages(selected, reference =>
        {
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            if (warm.TryGetValue(reference, out var verified)) return verified;
            activity?.Invoke($"Checking cached {ImageName(reference)} image");
            return Inspect(reference);
        });
        var missing = images.Values.Where(image => image.Id == null).Select(image => image.Reference).ToArray();
        checkSpace?.Invoke(missing.Length, MissingImageBytes(missing, manifest));
        if (estimateOnly) return;
        foreach (var reference in missing)
        {
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            PullRegistryImage(commands, reference, $"Pulling {ImageName(reference)} image", activity);
            var id = Inspect(reference, justPulled: true) ?? throw new InvalidDataException($"Expected linux/amd64 image after pull: {reference}");
            images[reference.Split('@').Last()] = (reference, id);
        }
        foreach (var (_, service) in plan["services"]!.AsObject())
        {
            string digest = ((string)service!["image"]!).Split('@').Last();
            service["image"] = images[digest].Reference;
            service["labels"] ??= new JsonObject();
            service["labels"]!["rokorag.image.id"] = images[digest].Id;
        }
    }

    static void ValidateRegistryReference(string reference)
    {
        if (!Regex.IsMatch(reference, @"\A[^@]+@sha256:[a-f0-9]{64}\z"))
            throw new InvalidDataException($"Missing release digest: {reference}");
    }

    internal static Dictionary<string, (string Reference, string? Id)> ResolveRegistryImages(IEnumerable<string> selected,
        Func<string, string?> inspect)
    {
        var images = new Dictionary<string, (string Reference, string? Id)>();
        foreach (string reference in selected.Distinct())
        {
            ValidateRegistryReference(reference);
            string digest = reference.Split('@')[1];
            // Another selected registry alias may already bind the same digest locally.
            if (images.TryGetValue(digest, out var first) && first.Id != null) continue;
            var id = inspect(reference);
            if (id != null || !images.ContainsKey(digest)) images[digest] = (reference, id);
        }
        return images;
    }

    internal static long MissingImageBytes(string[] missing, JsonObject manifest)
    {
        if (missing.Length == 0) return 0;
        var sizes = (manifest["images"] as JsonObject ?? new JsonObject()).SelectMany(service => service.Value!.AsObject())
            .Select(variant => variant.Value!).ToLookup(image => ((string)image["reference"]!).Split('@').Last());
        return missing.Sum(reference =>
        {
            foreach (var entry in sizes[reference.Split('@').Last()])
                if (entry["sizeBytes"] is JsonValue size && size.TryGetValue<long>(out var bytes) && bytes > 0) return bytes;
            throw new InvalidDataException($"Cannot estimate disk space. The release has no usable image size for {reference}.");
        });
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
