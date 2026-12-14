using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using Microsoft.WSL.Containers;

namespace RokoRAG.Deploy;

internal sealed class Runtime(DeploymentProfile profile, Session session, Commands commands,
    JsonObject stack, string stateDirectory, Func<string, string?, string> helper, int? maintenancePort = null,
    Action<string>? activity = null, MigrationConflict? recovery = null, bool restoringBackup = false, WaitHandle? stop = null)
{
    readonly string owner = profile.Name;
    readonly JsonObject services = stack["services"]!.AsObject();
    string Name(string resource) => $"{owner}-{resource}";
    string Volume(string key) => (string)stack["volumes"]![key]!["name"]!;
    string Network(string key) => Name(key);
    string KeyVolume => Name("volatile-keys");

    // WSLC enables all adapters at the container boundary. CUDA maps the
    // configured physical UUID to device zero within each workload.
    internal void CheckAccelerators(Action<string>? report)
    {
        const string probe = """
            import ctypes, os, uuid
            driver = ctypes.CDLL("libcuda.so.1")
            def check(result):
                if result != 0:
                    raise RuntimeError(f"CUDA driver error {result}")
            check(driver.cuInit(0))
            count = ctypes.c_int()
            check(driver.cuDeviceGetCount(ctypes.byref(count)))
            if count.value != 1:
                raise RuntimeError("The selected CUDA device is unavailable")
            device = ctypes.c_int()
            check(driver.cuDeviceGet(ctypes.byref(device), 0))
            raw = (ctypes.c_ubyte * 16)()
            check(driver.cuDeviceGetUuid(ctypes.byref(raw), device))
            if ("GPU-" + str(uuid.UUID(bytes=bytes(raw)))).lower() != os.environ["CUDA_VISIBLE_DEVICES"].lower():
                raise RuntimeError("CUDA selected a different GPU")
            """;
        foreach (string service in new[] { "docling", "fastembed" })
        {
            if (profile.GpuFor(service) is not { Length: > 0 } uuid) continue;
            report?.Invoke($"Checking {service} on {uuid}");
            string compute = service == "docling"
                ? "import torch; print(torch.ones(1, device='cuda').item())"
                : "from fastembed_service.accelerator import use_cuda; assert use_cuda()";
            try
            {
                commands.Wsl("run", "--rm", "--gpus", "all", "-e", $"CUDA_VISIBLE_DEVICES={uuid}",
                    "-e", $"NVIDIA_VISIBLE_DEVICES={uuid}", "-e", "FASTEMBED_DEVICE=cuda", "--entrypoint", "python",
                    (string)services[service]!["image"]!, "-c", probe + "\n" + compute);
            }
            catch (InvalidOperationException error)
            {
                throw new InvalidOperationException($"CUDA verification failed for {service} on {uuid}. Check the saved GPU and Windows NVIDIA driver.", error);
            }
        }
    }

    internal static IEnumerable<string> ContainerMemoryArguments(JsonNode spec)
    {
        if (spec["deploy"]?["resources"]?["limits"]?["memory"] is JsonNode memory)
        {
            yield return "--memory";
            yield return (string)memory!;
        }
        // PostgreSQL parallel index workers share this tmpfs within the container limit.
        if (spec["shm_size"] is JsonNode shmSize)
        {
            yield return "--shm-size";
            yield return (string)shmSize!;
        }
    }

    public static void Validate(JsonObject stack)
    {
        foreach (var (name, node) in stack["services"]!.AsObject())
        {
            if (name is not ("postgres" or "one-time-db-migrate") && !ServiceOrder.Contains(name))
                throw new InvalidDataException($"Unsupported Windows service {name}.");
            var spec = node!.AsObject();
            foreach (var field in spec.Select(x => x.Key))
                if (field is not ("image" or "command" or "entrypoint" or "environment" or "user" or "hostname" or "labels"
                    or "deploy" or "volumes" or "configs" or "secrets" or "networks" or "ports" or "healthcheck")
                    && (name != "postgres" || field != "shm_size"))
                    throw new InvalidDataException($"{name}: unsupported service setting {field}.");
            var deploy = spec["deploy"]!.AsObject();
            foreach (var field in deploy.Select(x => x.Key))
                if (field is not ("replicas" or "labels" or "placement" or "restart_policy" or "update_config" or "resources"))
                    throw new InvalidDataException($"{name}: unsupported deployment setting {field}.");
            if (deploy["placement"] is JsonObject placement &&
                (placement.Count != 1 || placement["constraints"] is not JsonArray constraints ||
                constraints.Any(c => (string?)c != "node.role == manager" &&
                    (string?)c != "node.labels.rokorag.installation == " + (string?)deploy["labels"]?["com.stowers.rokorag.managed"])))
                throw new InvalidDataException($"{name}: unsupported placement constraint.");
            if (deploy["restart_policy"] is JsonObject restart && (restart.Count != 2 ||
                (string?)restart["condition"] != "any" || (string?)restart["delay"] != "5s"))
                throw new InvalidDataException($"{name}: unsupported restart policy.");
            if (deploy["update_config"] is JsonObject update && (update.Count != 4 ||
                (int?)update["parallelism"] != 1 || (string?)update["failure_action"] != "pause" ||
                (string?)update["monitor"] is not ("10s" or "15s" or "60s") ||
                (string?)update["order"] is not ("stop-first" or "start-first")))
                throw new InvalidDataException($"{name}: unsupported update policy.");
            if (spec["healthcheck"] is JsonObject health &&
                (health.Any(f => f.Key is not ("test" or "interval" or "timeout" or "start_period" or "retries")) ||
                 health["test"] is not JsonArray test || test.Count < 2 || (string?)test[0] is not ("CMD" or "CMD-SHELL")))
                throw new InvalidDataException($"{name}: unsupported health check.");
            if (spec["networks"] is JsonObject networks &&
                networks.Any(n => n.Value!.AsObject().Any(f => f.Key != "aliases")))
                throw new InvalidDataException($"{name}: unsupported network attachment options.");
            if (deploy["resources"] is JsonObject limits &&
                (limits.Any(x => x.Key != "limits") || limits["limits"]!.AsObject().Any(x => x.Key != "memory")))
                throw new InvalidDataException($"{name}: unsupported resource reservation.");
            foreach (var mount in spec["volumes"]?.AsArray() ?? [])
            {
                if (mount!.AsObject().Any(f => f.Key is not ("type" or "source" or "target" or "read_only" or "bind")) ||
                    mount["bind"] is JsonObject bind && (bind.Count != 1 || (string?)bind["propagation"] != "rprivate"))
                    throw new InvalidDataException($"{name}: unsupported mount options.");
                if ((string?)mount["type"] == "volume") continue;
                var target = (string?)mount["target"];
                if (target == "/app/console/static/wslc-help" && name == "console" && (string?)mount["type"] == "bind" &&
                    (bool?)mount["read_only"] == true) continue;
                if (target == "/run/rokorag-dns" && name == "traefik" && (string?)mount["type"] == "bind" &&
                    (bool?)mount["read_only"] == true) continue;
                if ((string?)mount["type"] != "bind" || target is not ("/var/lib/rokorag/models" or "/run/rokorag-keys"
                    or "/run/rokorag-exports" or "/run/rokorag-ingress" or "/etc/traefik/dynamic" or "/etc/traefik/certificates"
                    or "/run/rokorag-ca"))
                    throw new InvalidDataException($"{name}: unsupported host mount {target}.");
            }
        }
    }

    void EnsureVolume(string name, bool volatileKeys = false)
    {
        if (commands.Inspect("volume", name) is JsonObject existing)
        {
            if ((string?)existing["Labels"]?["rokorag.installation"] != owner)
                throw new InvalidDataException($"Volume {name} belongs to a different installation.");
            return;
        }
        var args = new List<string> { "volume", "create", "-l", $"rokorag.installation={owner}" };
        if (volatileKeys) args.AddRange(["-d", "guest", "-o", "type=tmpfs", "-o", "device=tmpfs", "-o", "o=noswap"]);
        args.Add(name);
        commands.Wsl(args.ToArray());
    }

    internal void WithIndexingReview(Action<string> review)
    {
        string name = Name("indexing-review");
        var spec = services["rokorag"]!.DeepClone();
        spec["entrypoint"] = new JsonArray("/bin/sleep");
        spec["command"] = new JsonArray("infinity");
        // The review process needs only the API's installed libraries and DB credentials.
        // It never serves HTTP or publishes a port.
        try
        {
            // Use the installed volume and key. Schema migrations belong after the recovery copy.
            string database = Volume("postgres_data");
            var ledger = JsonNode.Parse(File.ReadAllText(Path.Combine(stateDirectory, "runtime.json")))!.AsObject();
            var volume = commands.Inspect("volume", database);
            if (volume == null || (string?)ledger["database"] != database ||
                (string?)volume["Labels"]?["rokorag.installation"] != owner ||
                (string?)volume["CreatedAt"] != (string?)ledger["databaseCreated"] ||
                !Guid.TryParse((string?)ledger["id"], out _))
                throw new DatabaseIdentityFailure();
            EnsureVolume(KeyVolume, true);
            PrepareKey((string)services["postgres"]!["image"]!, ledger, null);
            RunService("postgres");
            VerifyDatabase();
            if (commands.Inspect("container", name) is JsonObject stale) RemoveOwned(name, stale);
            Start("rokorag", spec, name, true);
            review(name);
        }
        finally
        {
            try
            {
                if (commands.Inspect("container", name) is JsonObject found) RemoveOwned(name, found);
            }
            finally { StopAndQuiesce(); }
        }
    }

    public void Apply(Action<string>? progress = null)
    {
        progress?.Invoke("database");
        ApplyDatabase(progress);
        if (restoringBackup) helper("verify-restored-database", null);
        progress?.Invoke("services");
        ReconcileReplicaCounts();
        VerifyPrivateNetwork();
        // The default Docling CPU pipeline needs its verified OCR weights before workers accept jobs.
        activity?.Invoke("Preparing Docling OCR models");
        commands.Wsl("run", "--rm", "-u", "0", "-v", $"{Name("models")}:/var/lib/rokorag/models",
            "--entrypoint", "/app/.venv/bin/python", (string)services["rokorag"]!["image"]!,
            "-c", "from shared.docling_models import prepare; prepare('rapidocr-latin')");
        if (services.ContainsKey("docling-audio"))
        {
            activity?.Invoke("Preparing Whisper tiny for audio transcription");
            commands.Wsl("run", "--rm", "-u", "0", "-v", $"{Name("models")}:/var/lib/rokorag/models",
                "--entrypoint", "/app/.venv/bin/python", (string)services["rokorag"]!["image"]!,
                "-c", "from shared.docling_models import prepare; prepare('whisper-tiny')");
        }
        foreach (string service in ServiceOrder.Where(services.ContainsKey))
        {
            if (stop?.WaitOne(0) == true) throw new OperationCanceledException();
            if (maintenancePort.HasValue && service is "mcp-direct" or "mcp-claude" or "mcp-tunnel-manager") continue;
            if (maintenancePort.HasValue && service.EndsWith("-worker", StringComparison.Ordinal)) continue;
            if (service is "one-time-clickhouse-user-scripts" or "one-time-signoz-schema-migrator")
            {
                activity?.Invoke($"Running {service}");
                string name = Name(service);
                var since = DateTimeOffset.UtcNow;
                var started = Start(service, services[service]!, name, true, retryFailedJob: true);
                if (service == "one-time-signoz-schema-migrator")
                    WaitForSigNoz(name, started, since, services[service]!);
                else Wait(name, service, true);
                continue;
            }
            RunService(service);
            if (service == "traefik" && (string?)profile.Document["ingress"]?["mode"] == "acme")
            {
                activity?.Invoke("Waiting for Let's Encrypt DNS validation and checking the served certificate");
                AcmeCertificate.Wait((string)profile.Document["ingress"]!["hostname"]!, maintenancePort ?? profile.HttpsPort,
                    commands, Name("traefik")).GetAwaiter().GetResult();
            }
            // Realm discovery must succeed before the OIDC proxies can become healthy.
            if (service == "keycloak")
            {
                progress?.Invoke("administrator");
                helper("administrator", null);
                progress?.Invoke("services");
            }
            if (service == "console")
            {
                activity?.Invoke("Verifying the Native gateway");
                helper("verify-gateway", null);
            }
        }
    }

    void WaitForSigNoz(string name, (string Id, int? Exit) started, DateTimeOffset since, JsonNode spec)
    {
        int exit = started.Exit ?? MigrationEvents.Wait(profile.Name, started.Id, since, activity);
        if (exit != 0)
        {
            string reason = $"SigNoz migration exited with code {exit}.";
            throw ReadinessFailure.Capture(profile, commands, name, reason, DateTimeOffset.UtcNow - since,
                new JsonObject { ["Status"] = "exited", ["ExitCode"] = exit }, new InvalidOperationException(reason));
        }
        // Use the same collector image and connection settings for its read-only schema checks.
        activity?.Invoke("Verifying the SigNoz schema");
        var verify = new List<string> { "run", "--rm", "--pull=never", "--network", Network("rokorag") };
        foreach (var (key, value) in spec["environment"]!.AsObject()) verify.AddRange(["-e", $"{key}={value}"]);
        verify.AddRange(["--entrypoint", "/bin/sh", (string)spec["image"]!, "-ec",
            "/signoz-otel-collector migrate sync check && /signoz-otel-collector migrate async check"]);
        commands.Wsl(verify.ToArray());
    }

    internal void PublishIngress()
    {
        maintenancePort = null;
        foreach (string name in ServiceOrder.Where(service => service.EndsWith("-worker", StringComparison.Ordinal) && services.ContainsKey(service)))
            RunService(name);
        RunService("traefik");
        foreach (string name in new[] { "mcp-direct", "mcp-claude", "mcp-tunnel-manager" }.Where(services.ContainsKey))
            RunService(name);
    }

    internal void StopAndQuiesce()
    {
        Stop();
        // A backup session must not auto-start old writers. Keep stopped service
        // containers for reuse; temporary jobs and the key holder are disposable.
        string listing = commands.Wsl("container", "list", "--all", "--format", "json");
        foreach (var line in listing.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
        {
            var entry = JsonNode.Parse(line)!;
            var name = (string?)(entry["Name"] ?? entry["Names"]);
            if (name == null || !name.StartsWith(owner + "-", StringComparison.Ordinal)) continue;
            var spec = commands.Inspect("container", name);
            if ((string?)spec?["Config"]?["Labels"]?["rokorag.installation"] != owner) continue;
            if (((string?)spec["Config"]?["Labels"]?["rokorag.spec"])?.StartsWith("v2-", StringComparison.Ordinal) == true &&
                (string?)spec["Config"]?["Labels"]?["rokorag.service"] is string service &&
                services.ContainsKey(service) && !service.StartsWith("one-time-", StringComparison.Ordinal))
                commands.Wsl("system", "session", "run", "docker", "update", "--restart=no", name);
            else RemoveOwned(name, spec);
        }
    }

    public void Stop()
    {
        // Stop callers first and PostgreSQL last, including any configured replicas.
        foreach (string service in ServiceOrder.Reverse().Append("postgres").Where(services.ContainsKey))
        {
            int replicas = (int?)services[service]!["deploy"]?["replicas"] ?? 1;
            for (int replica = replicas; replica >= 1; replica--)
            {
                string name = ReplicaName(service, replica);
                var found = commands.Inspect("container", name);
                if ((string?)found?["Config"]?["Labels"]?["rokorag.installation"] == owner &&
                    (bool?)found?["State"]?["Running"] == true)
                    commands.Wsl("container", "stop", "--time", "15", name);
            }
        }
    }

    public void RemoveDisabledClaudeServices()
    {
        // The tunnel manager owns the outbound connector. Stop it first when
        // the deployment profile no longer enables Claude.
        foreach (string service in new[] { "mcp-tunnel-manager", "mcp-claude", "mcp-direct" })
        {
            if (services.ContainsKey(service)) continue;
            string name = Name(service);
            if (commands.Inspect("container", name) is JsonObject existing)
                RemoveOwned(name, existing);
        }
    }

    // Bridge membership grants access to the mTLS gateway. Refuse a drifted session
    // before starting the gateway or handing it application credentials.
    void VerifyPrivateNetwork()
    {
        var allowed = new HashSet<string>();
        foreach (var (service, spec) in services)
        {
            bool attached = spec!["networks"] is JsonObject mappings
                ? mappings.ContainsKey("native-access")
                : spec["networks"]!.AsArray().Any(n => (string?)n == "native-access");
            if (!attached) continue;
            if (service == "console")
        {
            var budget = DeploymentProfile.DatabaseMemory(profile.Document);
            var key = budget.EmbeddingWarning.Length > 0 ? "ROKORAG_EMBEDDING_MEMORY_WARNING" : "ROKORAG_EMBEDDING_MEMORY_GUIDANCE";
            spec["environment"]![key] = budget.EmbeddingGuidance;
        }
        int replicas = (int?)spec["deploy"]?["replicas"] ?? 1;
            for (int i = 1; i <= replicas; i++) allowed.Add(ReplicaName(service, i));
        }
        var network = commands.Inspect("network", Network("native-access"))
            ?? throw new InvalidDataException("Missing Native access network.");
        foreach (var (_, endpoint) in network["Containers"]?.AsObject() ?? new JsonObject())
        {
            string container = (string)endpoint!["Name"]!;
            if (!allowed.Contains(container) ||
                (string?)commands.Inspect("container", container)?["Config"]?["Labels"]?["rokorag.installation"] != owner)
                throw new InvalidDataException($"Unexpected container on the Native access network: {container}.");
        }
        var gateway = commands.Inspect("container", Name("native-gateway"));
        if (gateway != null && (gateway["NetworkSettings"]!["Networks"]!.AsObject().Count != 1 ||
            gateway["NetworkSettings"]!["Networks"]![Network("native-access")] == null ||
            gateway["HostConfig"]?["PortBindings"] is JsonObject ports && ports.Count != 0))
            throw new InvalidDataException("Existing Native gateway has unexpected network attachments or published ports.");
    }

    void ReconcileReplicaCounts()
    {
        // Labels bind each replica to its service, so scale-down cannot remove a
        // similarly named container owned by another service or installation.
        string ids = commands.Wsl("container", "list", "--all", "-q", "--filter", $"label=rokorag.installation={owner}");
        foreach (string id in ids.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
        {
            var info = JsonNode.Parse(commands.Wsl("container", "inspect", id))![0]!.AsObject();
            var labels = info["Config"]!["Labels"]!;
            if ((string?)labels["rokorag.service"] is not string service) continue;
            if (!services.ContainsKey(service)) { RemoveOwned(id, info); continue; }
            int desired = (int?)services[service]!["deploy"]?["replicas"] ?? 1;
            if (int.TryParse((string?)labels["rokorag.replica"], out var replica) && replica > desired)
                RemoveOwned(id, info);
        }
    }

    string ReplicaName(string service, int replica) => Name(service) + (replica == 1 ? "" : $"-{replica}");

    internal void ApplyDatabase(Action<string>? progress = null)
    {
        var databaseVolume = Volume("postgres_data");
        var ledgerPath = Path.Combine(stateDirectory, "runtime.json");
        var ledger = File.Exists(ledgerPath) ? JsonNode.Parse(File.ReadAllText(ledgerPath))!.AsObject() : new JsonObject();
        void Save() => Installation.Write(ledgerPath, ledger.ToJsonString());
        var job = services["one-time-db-migrate"]!;
        string migration = Fingerprint(job);
        string? savedMigration = (string?)ledger["migration"];
        var conflict = new MigrationConflict(savedMigration, migration, databaseVolume, (string?)ledger["id"], (string?)ledger["databaseCreated"]);
        if (recovery != null && (!maintenancePort.HasValue || recovery != conflict))
            throw new InvalidDataException("The database or incoming migration changed after review. Reopen Setup to review it again.");
        var recordedVolume = commands.Inspect("volume", databaseVolume);
        bool hasVolume = recordedVolume != null;
        bool needsReview = !maintenancePort.HasValue && savedMigration != null && savedMigration != migration;
        if ((recovery != null || needsReview) && (!Guid.TryParse(conflict.InstallationId, out _) || string.IsNullOrWhiteSpace(conflict.VolumeCreated) ||
            (string?)recordedVolume?["Labels"]?["rokorag.installation"] != owner || (string?)ledger["database"] != databaseVolume ||
            (string?)recordedVolume?["CreatedAt"] != conflict.VolumeCreated))
            throw new DatabaseIdentityFailure();
        if (needsReview) throw new MigrationReviewRequired(conflict);
        if (ledger["databaseCreated"] != null && (string?)recordedVolume?["CreatedAt"] != (string?)ledger["databaseCreated"])
            throw new InvalidDataException("The saved PostgreSQL volume has been replaced.");
        if (ledger.ContainsKey("database") && (!hasVolume || (string?)ledger["database"] != databaseVolume))
            throw new InvalidDataException("Saved PostgreSQL volume is missing or its identity changed.");
        if (!ledger.ContainsKey("id"))
        {
            if (hasVolume) throw new InvalidDataException("Existing database has no matching installation identity.");
            ledger["id"] = Guid.NewGuid().ToString();
            Save();
        }
        foreach (var network in stack["networks"]!.AsObject())
        {
            string name = Network(network.Key);
            var found = commands.Inspect("network", name);
            if (found == null) commands.Wsl("network", "create", "--label", $"rokorag.installation={owner}", name);
            else if ((string?)found["Labels"]?["rokorag.installation"] != owner)
                throw new InvalidDataException($"Network {name} belongs to a different installation.");
        }
        foreach (var spec in services.Select(x => x.Value!))
            foreach (var mount in spec["volumes"]?.AsArray() ?? [])
                if ((string?)mount!["type"] == "volume") EnsureVolume(Volume((string)mount["source"]!));
        EnsureVolume(Name("models"));
        EnsureVolume(KeyVolume, true);
        ledger["database"] = databaseVolume;
        ledger["databaseCreated"] = (string?)commands.Inspect("volume", databaseVolume)!["CreatedAt"];
        Save();
        string image = (string)services["postgres"]!["image"]!;
        PrepareKey(image, ledger, Save);
        RunService("postgres");
        VerifyDatabase();
        if ((string?)ledger["migration"] != migration)
        {
            progress?.Invoke("migration");
            string name = Name("one-time-db-migrate");
            Start("one-time-db-migrate", job, name, true, retryFailedJob: true);
            Wait(name, "database migration", true);
            VerifyDatabase();
            ledger["migration"] = migration;
            Save();
        }
    }

    static readonly string[] ServiceOrder = {"keeper","one-time-clickhouse-user-scripts","clickhouse",
            "one-time-signoz-schema-migrator","signoz","otel-collector","native-gateway","rabbitmq","traefik","keycloak","fastembed","docling","docling-audio","bifrost",
            "oauth2-proxy","signoz-authz","native-configuration-worker","keycloak-audit-worker",
            "rokorag","mcp-direct","mcp-claude","mcp-tunnel-manager","console","docling-model-worker","indexing-worker","scan-worker"};

    static string Fingerprint(JsonNode value) =>
        Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value.ToJsonString())));

    void VerifyDatabase()
    {
        activity?.Invoke("Verifying PostgreSQL encryption");
        var env = services["postgres"]!["environment"]!;
        string answer = commands.Wsl("exec", "-u", "postgres", Name("postgres"), "psql", "-XAt",
            "-v", "ON_ERROR_STOP=1", "-U", (string)env["POSTGRES_USER"]!, "-d", (string)env["POSTGRES_DB"]!,
            "-c", "SELECT current_setting('pg_tde.wal_encrypt')::bool AND current_setting('pg_tde.enforce_encryption')::bool AND current_setting('server_encoding')='UTF8' AND current_setting('default_table_access_method')='tde_heap' AND NOT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_am a ON a.oid=c.relam WHERE c.relkind='r' AND c.relpersistence='p' AND n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' AND a.amname <> 'tde_heap'); SELECT pg_tde_verify_default_key();");
        if (answer.Split('\n')[0].Trim() != "t") throw new InvalidDataException("Database encryption verification failed.");
    }

    void PrepareKey(string image, JsonObject ledger, Action? save)
    {
        // Another mount must hold the tmpfs alive until postgres starts.
        string holder = Name("key-loader");
        if (commands.Inspect("container", holder) is not JsonObject found)
            commands.Wsl("run", "-d", "--name", holder, "--label", $"rokorag.installation={owner}", "--network", "none",
                "-u", "0", "-v", $"{KeyVolume}:/key", "--entrypoint", "/bin/sleep", image, "infinity");
        else
        {
            if ((string?)found["Config"]?["Labels"]?["rokorag.installation"] != owner)
                throw new InvalidDataException("Key loader ownership mismatch.");
            if ((bool?)found["State"]?["Running"] != true) commands.Wsl("start", holder);
        }
        commands.Wsl("exec", holder, "sh", "-ec", "findmnt -n -M /key -o FSTYPE,OPTIONS | grep -E '^tmpfs .*noswap'");
        string Request(string? candidate) => helper("key", new JsonObject
        {
            ["installation_id"] = (string?)ledger["id"],
            ["candidate"] = candidate
        }.ToJsonString());
        string key = Request(null);
        if (key == "missing")
        {
            if (save == null) throw new InvalidDataException("Restore the existing Native database key before reviewing index runs.");
            var files = commands.Wsl("run", "--rm", "--network", "none", "-v", $"{Volume("postgres_data")}:/check:ro", "--entrypoint", "ls", image, "-A", "/check");
            if (files.Length != 0 || ledger.ContainsKey("creationAttempted"))
                throw new InvalidDataException("Missing Native key for previously initialized data. Restore the original key.");
            // Windows Python writes CRLF to stdout. Bash needs LF, including in the SQL heredoc.
            string generate = helper("generator", null).ReplaceLineEndings("\n");
            // Keep the generator's PGDATA and candidate entirely on verified no-swap tmpfs.
            string workspace = "/key/generate-" + Guid.NewGuid().ToString("N");
            commands.Wsl("exec", holder, "install", "-d", "-o", "postgres", "-g", "postgres", workspace);
            commands.Wsl("exec", "-u", "postgres", holder, "bash", "-ec", generate.Replace("/work", workspace));
            string candidate = commands.Wsl("exec", holder, "base64", "-w0", workspace + "/tde.keyring");
            ledger["creationAttempted"] = true;
            save();
            key = Request(candidate);
        }
        // Never replace a live, different key. The private pipe keeps key bytes out of argv.
        Commands.Run("wslc", ["--session",owner,"exec","-i",holder,"sh","-ec",
            "umask 077; base64 -d >/key/incoming; chown postgres:postgres /key/incoming; if test -f /key/tde.keyring; then a=$(sha256sum /key/incoming); b=$(sha256sum /key/tde.keyring); rm /key/incoming; test \"${a%% *}\" = \"${b%% *}\"; else mv /key/incoming /key/tde.keyring; fi"], input: key);
    }

    void RunService(string service)
    {
        var spec = services[service]!;
        int replicas = (int?)spec["deploy"]?["replicas"] ?? 1;
        for (int i = 1; i <= replicas; i++)
        {
            string name = ReplicaName(service, i);
            var replicaSpec = spec;
            // The shared template uses Swarm's one-based slot to select a file queue.
            // Resolve it before hashing so previously created workers are replaced.
            if ((string?)spec["environment"]?["PIPELINE_SLOT"] == "{{.Task.Slot}}")
            {
                replicaSpec = spec.DeepClone();
                replicaSpec["environment"]!["PIPELINE_SLOT"] = i.ToString(System.Globalization.CultureInfo.InvariantCulture);
            }
            string label = replicas > 1 ? $"{service} replica {i}" : service;
            activity?.Invoke($"Starting {label}");
            Start(service, replicaSpec, name, false, i);
            activity?.Invoke($"Waiting for {label} to become ready");
            Wait(name, label, false, DirectHealthCommand(spec));
        }
    }

    void RemoveOwned(string name, JsonObject existing)
    {
        if ((string?)existing["Config"]?["Labels"]?["rokorag.installation"] != owner)
            throw new InvalidDataException($"Refusing to replace unowned container {name}.");
        commands.Wsl("remove", "-f", name);
    }

    (string Id, int? Exit) Start(string service, JsonNode spec, string name, bool job, int replica = 1, bool retryFailedJob = false)
    {
        // v2 containers start only under the deployment host when a session opens.
        // The engine restarts crashed services while that host is running.
        var definition = spec.DeepClone();
        // Release-scoped tags may change while the verified local image stays identical.
        if ((string?)spec["labels"]?["rokorag.image.id"] is string imageId) definition["image"] = imageId;
        string hash = "v2-" + Fingerprint(definition) + profile.GpuFor(service);
        if (DirectHealthCommand(spec) != null) hash += "-direct-health";
        if (maintenancePort.HasValue && service == "traefik") hash += $"-loopback-{maintenancePort}";
        var current = commands.Inspect("container", name);
        if (retryFailedJob && (string?)current?["State"]?["Status"] == "exited" && (int?)current["State"]?["ExitCode"] is int failed && failed != 0)
        {
            RemoveOwned(name, current);
            current = null;
        }
        if (current != null)
        {
            if ((string?)current["Config"]?["Labels"]?["rokorag.installation"] == owner &&
                (string?)current["Config"]?["Labels"]?["rokorag.spec"] == hash)
            {
                if ((bool?)current["State"]?["Running"] == true) return ((string)current["Id"]!, null);
                if (job && (string?)current["State"]?["Status"] == "exited")
                    return ((string)current["Id"]!, (int)current["State"]!["ExitCode"]!);
                if ((string?)current["State"]?["Status"] == "created")
                {
                    // Creation may have been interrupted before all private networks were attached.
                    RemoveOwned(name, current);
                }
                else
                {
                    commands.Wsl("start", name);
                    if (!job) commands.Wsl("system", "session", "run", "docker", "update", "--restart=always", name);
                    return ((string)current["Id"]!, null);
                }
            }
            else RemoveOwned(name, current);
        }
        var args = new List<string>{"create","--name",name,"--label",$"rokorag.installation={owner}",
            "--label",$"rokorag.spec={hash}","--label",$"rokorag.service={service}","--label",$"rokorag.replica={replica}","--restart","no"};
        if (profile.GpuFor(service) is { Length: > 0 }) args.AddRange(["--gpus", "all"]);
        if ((string?)spec["labels"]?["rokorag.telemetry"] == "true") args.AddRange(["--label", "rokorag.telemetry=true"]);
        var networks = spec["networks"] is JsonObject named
            ? named.Select(pair => pair.Key).ToArray()
            : spec["networks"]!.AsArray().Select(x => (string)x!).ToArray();
        IEnumerable<string> Aliases(string network) =>
            spec["networks"] is JsonObject mappings && mappings[network]?["aliases"] is JsonArray extra
                ? extra.SelectMany(alias => new[] { "--network-alias", (string)alias! }) : [];
        args.AddRange(["--network", Network(networks[0]), "--network-alias", service]);
        args.AddRange(Aliases(networks[0]));
        foreach (var (key, value) in spec["environment"]!.AsObject())
            args.AddRange(["-e", $"{key}={value}"]);
        foreach (var field in new[] { ("user", "--user"), ("hostname", "--hostname") })
            if (spec[field.Item1] != null) args.AddRange([field.Item2, (string)spec[field.Item1]!]);
        args.AddRange(ContainerMemoryArguments(spec));
        foreach (var port in spec["ports"]?.AsArray() ?? [])
        {
            // Model replicas are addressed by service DNS; only the first gets a debug port.
            if (name != Name(service)) continue;
            int published = (int)port!["published"]!;
            if (service == "traefik" && maintenancePort.HasValue)
            {
                if (published != profile.HttpsPort) continue;
                published = maintenancePort.Value;
            }
            var bind = service == "traefik" && !maintenancePort.HasValue ? "0.0.0.0" : "127.0.0.1";
            args.AddRange(["-p", $"{bind}:{published}:{port["target"]}/{port["protocol"]}"]);
        }
        foreach (var m in spec["volumes"]?.AsArray() ?? [])
        {
            string target = (string)m!["target"]!;
            string source = (string)m["source"]!;
            if ((string?)m["type"] == "volume") source = Volume(source);
            else if (target == "/run/rokorag-keys") source = KeyVolume;
            else if (target == "/var/lib/rokorag/models") source = Name("models");
            else if (!File.Exists(source) && !Directory.Exists(source))
                throw new InvalidDataException($"Missing mount for {service}: {target}.");
            args.AddRange(["-v", $"{source}:{target}" + ((bool?)m["read_only"] == true ? ":ro" : "")]);
        }
        if (DirectHealthCommand(spec) != null)
            args.Add("--no-healthcheck");
        else if (spec["healthcheck"] is JsonObject health)
        {
            var test = health["test"]!.AsArray().Select(x => (string)x!).ToArray();
            string cmd = test[0] == "CMD-SHELL" ? test[1] : string.Join(" ", test.Skip(1).Select(x => "'" + x.Replace("'", "'\"'\"'") + "'"));
            args.AddRange(["--health-cmd", cmd]);
            foreach (var field in new[] { "interval", "timeout", "retries", "start_period" })
                if (health[field] != null) args.AddRange(["--health-" + field.Replace('_', '-'), health[field]!.ToString()]);
        }
        string[] entry = spec["entrypoint"]?.AsArray().Select(x => (string)x!).ToArray() ?? [];
        if (entry.Length > 0) args.AddRange(["--entrypoint", entry[0]]);
        var command = spec["command"]?.AsArray().Select(x => (string)x!).ToArray() ?? [];
        if (entry.Length == 0 && spec["entrypoint"] != null && command.Length > 0)
        {
            args.AddRange(["--entrypoint", command[0]]);
            command = command[1..];
        }
        args.Add((string)spec["image"]!);
        args.AddRange(entry.Skip(1));
        args.AddRange(command);
        var id = commands.Wsl(args.ToArray());
        foreach (string network in networks.Skip(1)) commands.Wsl(["network", "connect", "--network-alias", service, .. Aliases(network), Network(network), name]);
        using var container = session.OpenContainer(name, ProcessOutputMode.Discard);
        container.Start();
        if (!job) commands.Wsl("system", "session", "run", "docker", "update", "--restart=always", name);
        return (id, null);
    }

    // WSL's health flag wraps commands in /bin/sh. The release's distroless
    // OAuth proxy needs its configuration check executed directly.
    static string[]? DirectHealthCommand(JsonNode spec) =>
        spec["healthcheck"]?["test"] is JsonArray test &&
        (string?)test[0] == "CMD" && (string?)test[1] == "/bin/oauth2-proxy"
            ? test.Skip(1).Select(arg => (string)arg!).ToArray()
            : null;

    void Wait(string name, string label, bool job, string[]? directCheck = null) =>
        WaitForContainer(profile, commands, name, job, directCheck, activity, stop, label);

    internal void RefreshMonitoringLogs()
    {
        if (!services.ContainsKey("otel-collector")) return;
        // Link only runtime-selected application logs into the collector's read-only
        // volume. Docker metadata and the daemon socket stay outside the container.
        const string link = """
            set -eu
            dir=$(docker volume inspect --format '{{.Mountpoint}}' "$2")
            test "$(docker volume inspect --format '{{index .Labels "rokorag.installation"}}' "$2")" = "$1"
            ids=$(docker ps -aq --filter "label=rokorag.installation=$1" --filter label=rokorag.telemetry=true)
            for id in $ids; do
                path=$(docker inspect --format '{{.LogPath}}' "$id")
                name=$(docker inspect --format '{{.Name}}' "$id")
                name=${name#/}
                case "$name" in "$1"-*) ;; *) exit 1 ;; esac
                case "$path" in /var/lib/docker/containers/*/*-json.log) ;; *) exit 1 ;; esac
                test -f "$path" || continue
                target="$dir/$name.log"
                if ! test "$path" -ef "$target"; then
                    ln -f "$path" "$target.new"
                    mv -f "$target.new" "$target"
                fi
            done
            """;
        commands.Wsl("system", "session", "run", "/bin/sh", "-c", link.ReplaceLineEndings("\n"),
            "monitoring-logs", owner, Volume("monitoring_logs"));
    }

    internal static void WaitForContainer(DeploymentProfile profile, Commands commands, string name,
        bool job, string[]? directCheck, Action<string>? report = null, WaitHandle? stop = null, string? label = null)
    {
        var elapsed = System.Diagnostics.Stopwatch.StartNew();
        JsonNode? info = null;
        string reason = "Could not inspect the container during startup.";
        try
        {
            var failure = PollContainer(label ?? name, job,
                () => info = JsonNode.Parse(commands.Wsl("inspect", name))![0]!["State"]!,
                () => elapsed.Elapsed, WaitForNextCheck, report);
            if (failure != null)
            {
                reason = failure;
                throw new InvalidOperationException(reason);
            }
            if (directCheck != null)
            {
                reason = "The startup command failed.";
                commands.Wsl(["exec", name, .. directCheck]);
            }
        }
        catch (OperationCanceledException) when (stop?.WaitOne(0) == true) { throw; }
        catch (Exception error)
        {
            ReadinessFailure failure;
            try { failure = ReadinessFailure.Capture(profile, commands, name, reason, elapsed.Elapsed, info, error); }
            catch (Exception)
            {
                failure = new(new(name, reason, (long)elapsed.Elapsed.TotalSeconds, null, null, null,
                    null, null, null, null, profile.Memory, profile.Cpus, null, null,
                    "Could not read readiness evidence."), error);
            }
            throw failure;
        }

        void WaitForNextCheck()
        {
            // Poll once per second. Let an in-flight migration finish before stopping its database.
            if (job || stop == null) Thread.Sleep(1000);
            else if (stop.WaitOne(1000)) throw new OperationCanceledException();
        }
    }

    // A terminal state returns its diagnostic reason. Continued initialization has no expiry.
    internal static string? PollContainer(string label, bool job, Func<JsonNode> inspect,
        Func<TimeSpan> elapsed, Action wait, Action<string>? report)
    {
        while (true)
        {
            var info = inspect();
            string? state = (string?)info["Status"];
            string? health = (string?)info["Health"]?["Status"];
            if (state == "exited")
                return job && (int?)info["ExitCode"] == 0 ? null : $"Container exited with code {info["ExitCode"]}.";
            if (state == "dead") return "The container is dead.";
            if (health == "unhealthy") return "The container health check reported unhealthy.";
            if (!job && (bool?)info["Running"] == true && health is null or "healthy") return null;

            var duration = elapsed();
            // Five minutes marks a slow start worth surfacing to the operator.
            if (duration >= TimeSpan.FromMinutes(5))
            {
                string observation = health == null ? $"Container state: {state}." : $"Container state: {state}. Health: {health}.";
                report?.Invoke($"{label} is taking longer than usual. Elapsed: {(long)duration.TotalMinutes}m {duration.Seconds}s. {observation} Continuing to wait.");
            }
            else
                report?.Invoke($"Waiting for {label} to {(job ? "finish" : "become ready")}. Last checked at {DateTimeOffset.Now:T}.");
            wait();
        }
    }
}
