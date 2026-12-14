using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using Json.Schema;

namespace RokoRAG.Deploy;

internal sealed record DeploymentProfile(string Name, string Storage, uint Memory, uint? Cpus, JsonObject Document)
{
    internal static void ValidateAcmeAddress(string hostname, string email)
    {
        if (Uri.CheckHostName(hostname) != UriHostNameType.Dns || !hostname.Contains('.') ||
            hostname.EndsWith('.') || hostname.EndsWith(".localhost", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("Enter a fully qualified hostname in your public Cloudflare DNS zone.");
        if (!System.Net.Mail.MailAddress.TryCreate(email, out var parsed) || parsed.Address != email || !parsed.Host.Contains('.'))
            throw new InvalidDataException("Enter a valid Let's Encrypt account email address.");
    }
    public int HttpsPort => (int?)Document["ingress"]?["port"] ?? 443;
    internal string? GpuFor(string service) => service switch
    {
        "docling" or "docling-audio" => (string?)Document["settings"]?["DOCLING_GPU_UUID"],
        "fastembed" => (string?)Document["settings"]?["FASTEMBED_GPU_UUID"],
        _ => null
    };
    internal bool UsesGpu => !string.IsNullOrEmpty(GpuFor("docling")) || !string.IsNullOrEmpty(GpuFor("fastembed"));

    public static DeploymentProfile Read(string filename) => Parse(File.ReadAllText(filename));

    internal static DeploymentProfile Parse(string json)
    {
        var profile = JsonNode.Parse(json)?.AsObject()
            ?? throw new InvalidDataException("Expected a deployment profile.");
        if ((string?)profile["runtime"] == "wsl-containers")
            WindowsProfileMigrations.Apply(profile);
        return Validate(profile);
    }

    static DeploymentProfile Validate(JsonObject profile)
    {
        if (profile["runtime"]?.GetValue<string>() != "wsl-containers")
            throw new InvalidDataException("This profile selects Linux Swarm. Use its existing setup command.");
        var schema = JsonSchema.FromFile(Path.Combine(AppContext.BaseDirectory, "deployment.schema.json"));
        var evaluation = schema.Evaluate(profile, new EvaluationOptions { OutputFormat = OutputFormat.List });
        if (!evaluation.IsValid)
        {
            var fields = evaluation.Details.Where(x => !x.IsValid && x.HasErrors)
                .Select(x => x.InstanceLocation.ToString()).Distinct();
            throw new InvalidDataException("Invalid deployment profile. Check fields: " + string.Join(", ", fields));
        }
        string name = (string)profile["stack"]!;
        if (!Regex.IsMatch(name, @"^[a-z][a-z0-9-]{0,30}$"))
            throw new InvalidDataException("Use up to 31 lowercase letters, digits and hyphens, starting with a letter.");
        var settings = profile["settings"]!.AsObject();
        if (!(bool)profile["native_agent"]! || (bool)profile["insecure_local_development"]! ||
            (string?)profile["ingress"]?["mode"] is not ("generated" or "manual" or "acme") ||
            profile["backup_storage"] is not null)
            throw new InvalidDataException("Select supported HTTPS settings and Native. Linux backup storage is unsupported in this deployment path.");
        if (profile["ingress"] is JsonObject ingress && (string?)ingress["mode"] == "acme")
        {
            if ((string?)ingress["challenge"] != "cloudflare" || (bool?)ingress["staging"] == true)
                throw new InvalidDataException("Select Let's Encrypt production with Cloudflare DNS validation for the Windows Console.");
            ValidateAcmeAddress((string)ingress["hostname"]!, (string?)ingress["email"] ?? "");
        }
        foreach (var key in new[] { "DOCLING_GPU_UUID", "FASTEMBED_GPU_UUID" })
            if ((string?)settings[key] is { Length: > 0 } gpu &&
                (!gpu.StartsWith("GPU-", StringComparison.Ordinal) || !Guid.TryParseExact(gpu.Substring(4), "D", out _)))
                throw new InvalidDataException($"Select a complete NVIDIA GPU UUID for {key}, or leave it empty for CPU.");
        if ((string?)settings["MCP_ENABLED"] == "true" &&
            ((string?)settings["MCP_CLAUDE_ENABLED"] != "true" || (string?)settings["MCP_OPENAI_ENABLED"] != "false" ||
             (string?)settings["MCP_IDENTITY_MODE"] != "native_single_user"))
            throw new InvalidDataException("Windows MCP supports Claude through Cloudflare in Personal mode. Set MCP_CLAUDE_ENABLED to true, MCP_OPENAI_ENABLED to false, and MCP_IDENTITY_MODE to native_single_user.");
        var wsl = profile["wsl_containers"]!;
        if ((bool)profile["observability"]! && ((uint?)wsl["memory_mb"] ?? 8192) < MinimumMonitoringMemory)
            throw new InvalidDataException("Allocate at least 6144 MiB to WSL for the installation with SigNoz.");
        if (wsl["postgres_memory_mib"] is {} configured)
        {
            // Profiles approved before replica-based sizing retain their original
            // limits on normal start. Resource review always uses current sizing.
            var budget = DatabaseMemory(profile);
            if (!budget.Allows((uint)configured)) throw new InvalidDataException($"Enter a PostgreSQL budget from {PostgresMemory.ContainerMinimumMiB} MiB through the WSL allocation.");
        }
        if (wsl["embedding_memory_mib"] is {} embedding && (uint)embedding > ((uint?)wsl["memory_mb"] ?? 8192))
            throw new InvalidDataException("Enter an embedding budget within the WSL allocation.");
        string storage = (string)wsl["storage_path"]!;
        if (!Path.IsPathFullyQualified(storage) || storage.StartsWith(@"\\", StringComparison.Ordinal))
            throw new InvalidDataException("Choose an absolute Windows storage directory on a local drive.");
        return new(name, Path.GetFullPath(storage), (uint?)wsl["memory_mb"] ?? 8192, (uint?)wsl["cpu_count"], profile);
    }

    internal static PostgresMemory DatabaseMemory(JsonObject profile)
    {
        var settings = profile["settings"]!;
        int Count(string key, int fallback) => settings[key] is {} n ? int.Parse(n.GetValue<string>()) : fallback;
        return PostgresMemory.Size((uint?)profile["wsl_containers"]?["memory_mb"] ?? 8192,
            Count("PIPELINE_QUEUE_COUNT", 4), Count("PARSING_CONCURRENCY", 1), Count("EMBEDDING_CONCURRENCY", 1),
            !string.IsNullOrEmpty((string?)settings["DOCLING_GPU_UUID"]), !string.IsNullOrEmpty((string?)settings["FASTEMBED_GPU_UUID"]),
            (string?)settings["DOCLING_AUDIO_ENABLED"] == "true", (bool?)profile["observability"] == true,
            legacyEmbedding: profile["wsl_containers"]?["postgres_memory_sizing_version"] == null && profile["wsl_containers"]?["postgres_memory_mib"] != null,
            embeddingBudget: (uint?)profile["wsl_containers"]?["embedding_memory_mib"]);
    }

    // The guide only creates a profile. The release planner and executor also accept
    // hand-edited profiles and do not require answering the questions again.
    public static void Configure(string destination, string template, string source)
    {
        if (File.Exists(destination)) throw new IOException("Choose a new filename to preserve your existing settings.");
        var profile = JsonNode.Parse(File.ReadAllText(template))!.AsObject();
        if ((int?)profile["version"] != 1)
            throw new InvalidDataException("Choose the deployment JSON produced by Linux setup as the starting profile.");
        string Ask(string prompt, string fallback)
        {
            Console.Write($"{prompt} [{fallback}]: ");
            var answer = Console.ReadLine() ?? throw new EndOfStreamException("Setup input ended before the profile was saved.");
            return string.IsNullOrWhiteSpace(answer) ? fallback : answer.Trim();
        }
        var name = Ask("Installation name", (string?)profile["stack"] ?? "rokorag");
        var host = Ask("Console HTTPS hostname", (string?)profile["ingress"]?["hostname"] ?? "rokorag.localhost");
        if (Uri.CheckHostName(host) == UriHostNameType.Unknown)
            throw new InvalidDataException("Enter a hostname or IP address without a scheme, port or path.");
        if (!int.TryParse(Ask("Console HTTPS port", "443"), out int port) || port is < 1 or > 65535)
            throw new InvalidDataException("Enter an HTTPS port from 1 to 65535.");
        var storage = Ask("Windows directory for container storage", Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "RokoRAG", "wsl"));
        var audio = Ask("Install audio transcription? (y/n)", "n");
        profile["settings"]!["DOCLING_AUDIO_ENABLED"] = audio.ToLowerInvariant() switch
        {
            "y" or "yes" => "true",
            "n" or "no" => "false",
            _ => throw new InvalidDataException("Choose y or n for audio transcription.")
        };
        // CLI-created Windows installations also enable monitoring. Size for the
        // template's actual concurrency, which can differ from the wizard presets.
        profile["observability"] = true;
        uint embedding = uint.Parse(Ask("Embedding memory budget in MiB (0 for hosted-only planning)", PostgresMemory.DefaultEmbeddingMiB.ToString()));
        profile["wsl_containers"] = new JsonObject { ["embedding_memory_mib"] = embedding };
        var memory = uint.Parse(Ask("Session memory in MiB", (DatabaseMemory(profile).ReserveMiB + 2048).ToString()));
        profile["wsl_containers"] = new JsonObject { ["memory_mb"] = memory, ["embedding_memory_mib"] = embedding };
        var range = DatabaseMemory(profile);
        Console.WriteLine(range.Summary);
        Console.WriteLine(range.EmbeddingGuidance);
        string choice = Ask("PostgreSQL memory budget in MiB (auto for recommended)", "auto");
        uint? postgres = choice == "auto" ? null : uint.Parse(choice);
        string advice = range.Advice(postgres ?? range.Suggested).Trim();
        if (advice.Length > 0) Console.WriteLine(advice);
        Create(destination, profile, source, name, host, port, storage, memory, null,
            postgres, embeddingMiB: embedding);
        Console.WriteLine($"Saved Windows deployment profile to {destination}.");
    }

    internal static void Create(string destination, JsonObject profile, string source, string name,
        string host, int port, string storage, uint memory, uint? cpus, uint? postgresMiB = null, bool diskEstimate = false, uint embeddingMiB = PostgresMemory.DefaultEmbeddingMiB)
    {
        if ((int?)profile["version"] != 1)
            throw new InvalidDataException("Choose the deployment JSON produced by Linux setup as the starting profile.");
        foreach (var key in new[] { "$schema", "_instructions", "docker_context", "wsl_distribution", "wsl_runtime_sid", "backup_storage" })
            profile.Remove(key);
        profile["stack"] = name;
        profile["version"] = 2;
        profile["runtime"] = "wsl-containers";
        profile["wsl_containers"] = new JsonObject { ["memory_mb"] = memory, ["storage_path"] = storage };
        if (cpus.HasValue) profile["wsl_containers"]!["cpu_count"] = cpus.Value;
        profile["ingress"] = new JsonObject
        {
            ["version"] = 1,
            ["hostname"] = host,
            ["port"] = port,
            ["mode"] = "generated",
            ["revision"] = Guid.NewGuid().ToString("N")
        };
        profile["native_agent"] = true;
        profile["insecure_local_development"] = false;
        profile["observability"] = true;
        var settings = profile["settings"]!.AsObject();
        settings["STACK_NAME"] = name;
        settings["NATIVE_AGENT_CLIENT_MODE"] = "grpc";
        foreach (string key in new[] { "MCP_OPENAI_ENABLED", "TRAEFIK_DASHBOARD_ENABLED" }) settings[key] = "false";
        settings["DOCLING_AUDIO_ENABLED"] ??= "false";
        EnableChatClientServices(settings);
        foreach (string key in new[] { "DOCLING_GPU_UUID", "FASTEMBED_GPU_UUID" }) settings[key] ??= "";
        string normalized = Commands.Run(PackageLayout.Python(source),
            ["-m", "scripts.deployment.windows_plan", "normalize", destination], source, profile.ToJsonString());
        profile = JsonNode.Parse(normalized)!.AsObject();
        if (!diskEstimate)
        {
            profile["wsl_containers"]!["embedding_memory_mib"] = embeddingMiB;
            profile["wsl_containers"]!["postgres_memory_auto"] = postgresMiB == null;
            profile["wsl_containers"]!["postgres_memory_sizing_version"] = PostgresMemory.SizingVersion;
            profile["wsl_containers"]!["postgres_memory_mib"] = postgresMiB ?? DatabaseMemory(profile).Suggested;
        }
        Validate(profile);
        using var file = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None);
        System.Text.Json.JsonSerializer.Serialize(file, profile, new System.Text.Json.JsonSerializerOptions { WriteIndented = true });
    }

    // These services let Console provision a connection later. Tunnel and
    // sign-in credentials are created by the Console's Chat clients workflow.
    internal const uint MinimumMonitoringMemory = 6144;

    internal static void EnableUpdateServices(JsonObject document)
    {
        document["observability"] = true;
        var wsl = document["wsl_containers"]!;
        wsl["memory_mb"] = Math.Max((uint?)wsl["memory_mb"] ?? 8192, MinimumMonitoringMemory);
        EnableChatClientServices(document["settings"]!.AsObject());
    }

    internal static void EnableChatClientServices(JsonObject settings)
    {
        settings["MCP_ENABLED"] = "true";
        settings["MCP_CLAUDE_ENABLED"] = "true";
        settings["MCP_OPENAI_ENABLED"] = "false";
        settings["MCP_IDENTITY_MODE"] = "native_single_user";
    }
}
