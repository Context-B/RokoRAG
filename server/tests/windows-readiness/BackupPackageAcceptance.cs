using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Exercise the Setup package reader, volume promotion and recovered TDE key
// in a new two-core WSLC guest after the physical fixture's source is removed.
internal static class BackupPackageAcceptance
{
    internal static void Run(Commands commands, string requestFile)
    {
        var request = JsonNode.Parse(File.ReadAllText(requestFile))!;
        string Get(string name) => (string)request[name]!;
        string postgres = Get("postgres"), console = Get("console"), package = Get("package");
        string identity = BackupReview.ReadIdentity(Get("identity_file"));
        commands.Wsl("image", "load", "--input", Get("images"));
        var review = BackupReview.Inspect(commands, package, identity, postgres, console, null,
            new Progress<string>(message => Console.WriteLine(message)));
        var material = JsonNode.Parse(commands.WslWithInput(JsonSerializer.Serialize(new
            { identity, image = postgres, console, material = true }), "run", "--rm", "-i", "--network", "none",
            "-v", package + ":/input/package:ro", "-v", "candidate:/recovery", "--entrypoint", "/app/.venv/bin/python",
            console, "-m", "console.windows_restore_worker"))!;
        if (!JsonNode.DeepEquals(review, material["review"])) throw new Exception("Review changed during restore.");
        string pgdata = "/var/lib/postgresql/18/docker";
        Installation.PublishRecoveredDatabase(commands, "candidate", "database", postgres, pgdata, "18", replacement: true);
        commands.Wsl("volume", "create", "-d", "guest", "-o", "type=tmpfs", "-o", "device=tmpfs", "-o", "o=noswap", "keys");
        commands.Wsl("run", "-d", "--name", "key-holder", "--network", "none", "--user", "0",
            "-v", "keys:/recovery", "--entrypoint", "sleep", postgres, "infinity");
        commands.WslWithInput((string)material["key"]!, "exec", "-i", "key-holder", "bash", "-ec",
            "findmnt -n -M /recovery -o FSTYPE,OPTIONS | grep -qE '^tmpfs .*noswap'; umask 077; base64 -d > /recovery/tde.keyring; chown -R postgres:postgres /recovery");
        commands.Wsl("run", "-d", "--name", "restored", "--network", "none", "--user", "postgres",
            "-v", "database:/var/lib/postgresql", "-v", "keys:/recovery:ro", "--entrypoint", "/usr/pgsql-18/bin/postgres",
            postgres, "-D", pgdata, "-c", "shared_preload_libraries=pg_tde", "-c", "listen_addresses=",
            "-c", "unix_socket_directories=/tmp");
        string Sql(string query) => commands.Wsl("exec", "restored", "psql", "-h", "/tmp", "-U", "rokorag", "-d", "rokorag",
            "-XAt", "-v", "ON_ERROR_STOP=1", "-c", query);
        // WAL replay on the minimum-size guest can briefly reject connections.
        if (!SpinWait.SpinUntil(() =>
        {
            try { return Sql("SELECT NOT pg_is_in_recovery()") == "t"; }
            catch (InvalidOperationException) { return false; }
        }, TimeSpan.FromMinutes(2))) throw new Exception("Restored encrypted PostgreSQL did not become ready.");
        if (Sql("SELECT path FROM documents ORDER BY id") != "fixture.pdf" ||
            Sql("SELECT id FROM chunks ORDER BY embedding <-> '[1,0,0]' LIMIT 1") != "1")
            throw new Exception("Recovered rows or nearest-neighbor search differ from the backup.");
        Console.WriteLine("Verified encrypted database recovery and vector search in a fresh 2-CPU, 4096 MiB WSL session.");
    }
}
