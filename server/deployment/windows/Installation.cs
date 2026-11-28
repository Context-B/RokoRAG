using System.Security.AccessControl;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Security.Principal;

using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;

namespace RokoRAG.Deploy;

internal sealed class Installation(DeploymentProfile profile, string profilePath, string release, string source)
{
    readonly string stateBase = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RokoRAG", "deployments");
    string State => Path.Combine(stateBase, profile.Name);
    string Python => Path.Combine(source, ".venv", "Scripts", "python.exe");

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
        if (action is "prepare" or "administrator")
            foreach (var address in NetworkInterface.GetAllNetworkInterfaces()
                .SelectMany(adapter => adapter.GetIPProperties().UnicastAddresses))
                args.AddRange(["--local-address", address.Address.ToString()]);
        return Commands.Run(Python, args,
            source, input, interactive: action is "enroll" or "administrator");
    }

    public bool ReconcileClaudeSignIn()
    {
        if ((string?)profile.Document["settings"]?["MCP_ENABLED"] != "true")
            throw new InvalidOperationException("Enable Claude in the Windows deployment profile first.");
        return Helper("reconcile-claude-signin") == "ready";
    }

    public void Execute(bool apply)
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(release, "release-manifest.json")))!.AsObject();
        if ((string?)manifest["platform"] != "linux/amd64" || (string?)manifest["artifact"] != "docker")
            throw new InvalidDataException("Select an extracted linux-amd64 RokoRAG application release.");
        var plan = JsonNode.Parse(Helper("plan"))!.AsObject();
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

        // Match the Windows side of Traefik's wildcard TCP binding.
        var listener = new TcpListener(IPAddress.Any, port) { ExclusiveAddressUse = true };
        try { listener.Start(); }
        catch (SocketException error)
        {
            throw new InvalidOperationException($"Windows cannot bind HTTPS port {port}. Set ingress.port in the deployment profile to a free TCP port, such as 9443.", error);
        }
        finally { listener.Stop(); }

        if (!File.Exists(Path.Combine(State, "identity", "identity.json")) && Console.IsInputRedirected)
            throw new InvalidOperationException("First installation requires an interactive terminal and an available Native pairing.");

        // Enrollment, credentials and state are private to the invoking Windows identity.
        var security = new DirectorySecurity();
        security.SetAccessRuleProtection(true, false);
        security.AddAccessRule(new FileSystemAccessRule(WindowsIdentity.GetCurrent().User!, FileSystemRights.FullControl,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        var stateDir = new DirectoryInfo(State);
        if (stateDir.Exists && (stateDir.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException("Installation state must be a local directory.");
        stateDir.Create(security);
        // The existence check caches a missing directory on the first run.
        stateDir.Refresh();
        if ((stateDir.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new InvalidDataException("Installation state must be a local directory.");
        stateDir.SetAccessControl(security);
        using var operation = new FileStream(Path.Combine(State, "apply.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        string storage = Path.Combine(profile.Storage, profile.Name);
        string savedPath = Path.Combine(State, "storage.txt");
        if (File.Exists(savedPath) && !string.Equals(File.ReadAllText(savedPath), storage, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The saved installation uses another WSL storage directory.");
        if (!File.Exists(savedPath)) Write(savedPath, storage);
        var missing = WslcService.GetMissingComponents();
        if (missing.Count != 0) throw new InvalidOperationException($"Missing WSL components: {missing}.");
        Helper("enroll");
        var prepared = JsonNode.Parse(Helper("prepare"))!.AsObject();
        Directory.CreateDirectory(storage);
        var settings = new SessionSettings(profile.Name, storage) { MemorySizeInMB = profile.Memory, HostLoopback = "host.wslc.internal" };
        if (profile.Cpus is uint n) settings.CpuCount = n;
        using var session = new Session(settings);
        session.Start();
        var commands = new Commands(profile.Name);
        var runtime = new Runtime(profile, session, commands, prepared, State, Helper);
        runtime.RemoveDisabledClaudeServices();
        Acquire(session, commands, prepared, manifest);
        runtime.Apply();

        Console.WriteLine("Containers started. The foreground deployment owns this session. Press Ctrl+C to stop it.");
        using var stopped = new ManualResetEventSlim();
        ConsoleCancelEventHandler stop = (_, e) => { e.Cancel = true; stopped.Set(); };
        Console.CancelKeyPress += stop;
        // Keep the installation lock while this foreground process owns the session.
        try
        {
            if (!prepared["services"]!.AsObject().ContainsKey("mcp-claude")) stopped.Wait();
            else
            {
                bool failed = false;
                do
                {
                    try
                    {
                        ReconcileClaudeSignIn();
                        failed = false;
                    }
                    catch (InvalidOperationException error)
                    {
                        if (!failed) Console.Error.WriteLine(error.Message);
                        failed = true;
                    }
                    // Let Native acknowledge new Cloudflare settings without a redeploy.
                } while (!stopped.Wait(TimeSpan.FromSeconds(30)));
            }
        }
        finally { Console.CancelKeyPress -= stop; }
    }

    void Acquire(Session session, Commands commands, JsonObject plan, JsonObject manifest)
    {
        var archive = manifest["imageArchive"];
        var selected = plan["services"]!.AsObject().Select(item => (string)item.Value!["image"]!).Distinct().ToArray();
        var bundled = archive?["references"]?.AsArray().Select(item => (string)item!).ToHashSet()
            ?? manifest["images"]!.AsObject().SelectMany(service => service.Value!.AsObject())
                .Select(variant => (string)variant.Value!["reference"]!).ToHashSet();
        string cachePath = Path.Combine(State, "images.json");
        var cache = File.Exists(cachePath) ? JsonNode.Parse(File.ReadAllText(cachePath))!.AsObject() : new JsonObject();
        string? ImageId(string reference)
        {
            try { return (string?)JsonNode.Parse(commands.Wsl("image", "inspect", reference))![0]!["Id"]; }
            catch (InvalidOperationException) { return null; }
        }
        string? checksum = (string?)archive?["sha256"];
        var verified = new Dictionary<string, string>();
        foreach (string reference in selected)
        {
            string? id = ImageId(reference);
            if (id != null && (reference.Contains("@sha256:", StringComparison.Ordinal) ||
                (bundled.Contains(reference) && checksum != null && (string?)cache["archive"] == checksum &&
                (string?)cache["references"]?[reference] == id))) verified[reference] = id;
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
                var needed = selected.Where(reference => bundled.Contains(reference) && !verified.ContainsKey(reference));
                Helper("images", System.Text.Json.JsonSerializer.Serialize(new { destination = filtered, references = needed }));
                session.LoadImage(filtered);
            }
            finally { File.Delete(filtered); }
        }
        foreach (string reference in selected)
        {
            if (verified.ContainsKey(reference)) continue;
            if (archive == null || !bundled.Contains(reference))
                session.PullImage(new PullImageOptions(reference));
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
}
