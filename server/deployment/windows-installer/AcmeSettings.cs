using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text.Json;
using System.Text.Json.Nodes;
using RokoRAG.Deploy;

namespace RokoRAG.Setup;

// Only the non-secret fields go into deployment.json. Each credential revision is immutable.
internal sealed class AcmeSettings(string hostname, string email, string token)
{
    internal string Hostname => hostname;
    internal void Validate()
    {
        DeploymentProfile.ValidateAcmeAddress(hostname, email);
        SetupInstallation.ValidateAddress(hostname);
        if (token.Length is 0 or > 4096 || token.Any(c => c is < '!' or > '~'))
            throw new InvalidOperationException("Enter a Cloudflare DNS API token.");
    }

    internal JsonObject Stage(string payload, bool probeRunning)
    {
        Validate();
        var installation = SetupInstallation.Open(payload);
        Installation.EnsurePrivateState(installation.State);
        var document = DeploymentProfile.Read(SetupInstallation.ProfilePath).Document;
        var ingress = document["ingress"]!.AsObject();
        string revision = Guid.NewGuid().ToString("N");
        ingress.Remove("validity_days");
        ingress.Remove("staging");
        ingress["mode"] = "acme";
        ingress["challenge"] = "cloudflare";
        ingress["hostname"] = hostname;
        ingress["email"] = email;
        ingress["revision"] = revision;
        var candidate = DeploymentProfile.Parse(document.ToJsonString());
        var directory = Path.Combine(installation.State, "ingress", "dns", revision);
        Directory.CreateDirectory(directory);
        var tokenPath = Path.Combine(directory, "token");
        Installation.Write(tokenPath, token);
        try
        {
            if (probeRunning) Probe(candidate.Name, revision, directory);
            return document;
        }
        catch { File.Delete(tokenPath); throw; }
    }

    void Probe(string owner, string revision, string directory)
    {
        var commands = new Commands(owner);
        var active = commands.Inspect("container", owner + "-traefik");
        if ((string?)active?["Config"]?["Labels"]?["rokorag.installation"] != owner)
            throw new InvalidOperationException("Start the installed RokoRAG gateway before checking the DNS certificate.");
        string image = (string)active!["Config"]!["Image"]!;
        string volume = owner + "-acme-" + revision;
        // JSON is valid YAML; Traefik's file provider selects its decoder by extension.
        string route = Path.Combine(directory, "probe.yml");
        string name = owner + "-acme-probe-" + revision;
        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        Installation.Write(route, JsonSerializer.Serialize(new { http = new { routers = new { probe = new {
            rule = $"Host(`{hostname}`)", entryPoints = new[] { "probe" }, service = "noop@internal", tls = new { certResolver = "rokorag" }
        } } } }));
        if (commands.Inspect("volume", volume) != null)
            throw new IOException("The proposed certificate revision already exists. Retry with a new revision.");
        commands.Wsl("volume", "create", "--label", $"rokorag.installation={owner}", volume);
        bool started = false;
        bool validated = false;
        try
        {
            commands.Wsl("run", "-d", "--rm", "--name", name, "-p", $"127.0.0.1:{port}:8443",
                "-v", $"{directory}:/run/rokorag-dns:ro", "-v", $"{volume}:/var/lib/traefik",
                "-e", "CF_DNS_API_TOKEN_FILE=/run/rokorag-dns/token", "--entrypoint", "sh", image, "-ec",
                // Bound the probe lifetime if Windows closes Setup before its finally block runs.
                "exec timeout 330 traefik \"$@\"", "probe",
                "--providers.file.filename=/run/rokorag-dns/probe.yml", "--entrypoints.probe.address=:8443",
                "--certificatesresolvers.rokorag.acme.email=" + email,
                "--certificatesresolvers.rokorag.acme.storage=/var/lib/traefik/acme.json",
                "--certificatesresolvers.rokorag.acme.dnschallenge.provider=cloudflare");
            started = true;
            AcmeCertificate.Wait(hostname, port, commands, name).GetAwaiter().GetResult();
            validated = true;
        }
        finally
        {
            try
            {
                if (started && commands.Inspect("container", name) != null) commands.Wsl("stop", name);
                if (!validated) commands.Wsl("volume", "remove", volume);
            }
            finally { File.Delete(route); }
        }
    }
}
