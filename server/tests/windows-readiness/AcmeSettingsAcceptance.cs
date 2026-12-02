using System.Text.Json.Nodes;
using RokoRAG.Deploy;
using RokoRAG.Setup;

// Exercise the profile accepted by Setup and its real rollback journal without
// stopping the installed gateway or sending requests to a public DNS account.
internal static class AcmeSettingsAcceptance
{
    internal static void Run(string directory)
    {
        var candidate = new JsonObject {
            ["runtime"] = "wsl-containers", ["version"] = 2, ["stack"] = "preview",
            ["observability"] = false, ["native_agent"] = true, ["insecure_local_development"] = false,
            ["settings"] = new JsonObject(),
            ["wsl_containers"] = new JsonObject { ["memory_mb"] = 8192, ["storage_path"] = directory },
            ["ingress"] = new JsonObject { ["version"] = 1, ["hostname"] = "console.example.org", ["mode"] = "acme",
                ["revision"] = Guid.NewGuid().ToString("N"), ["email"] = "admin@example.org", ["challenge"] = "cloudflare" }
        };
        DeploymentProfile.Parse(candidate.ToJsonString());
        var ingress = candidate["ingress"]!.AsObject();
        void Reject(string field, string value)
        {
            var changed = candidate.DeepClone();
            changed["ingress"]![field] = value;
            try { DeploymentProfile.Parse(changed.ToJsonString()); }
            catch (InvalidDataException) { return; }
            throw new Exception($"Invalid DNS validation input accepted: {field}.");
        }
        Reject("hostname", "127.0.0.1");
        Reject("hostname", "singlehost");
        Reject("challenge", "http");
        Reject("email", "invalid");
        string path = Path.Combine(directory, "profile.json"), journal = Path.Combine(directory, "rollback.json");
        var original = candidate.DeepClone();
        original["ingress"] = new JsonObject { ["version"] = 1, ["mode"] = "generated", ["hostname"] = "original",
            ["revision"] = Guid.NewGuid().ToString("N") };
        File.WriteAllText(path, original.ToJsonString());
        bool restored = false;
        var change = new AdvancedConfiguration.SettingsChange(path, journal, () => { }, _ =>
        {
            if ((string?)DeploymentProfile.Read(path).Document["ingress"]?["revision"] == (string?)ingress["revision"])
                throw new AcmeFailure("Cloudflare could not authorize DNS validation.");
            restored = File.ReadAllText(path) == original.ToJsonString();
        });
        change.Prepare(original.ToJsonString());
        try { change.Apply(candidate, null); }
        catch (InvalidOperationException error) when (error.Message.Contains("Cloudflare")) { }
        if (!restored || File.Exists(journal)) throw new Exception("Failed DNS challenge did not restore the original settings.");
        change.Prepare(original.ToJsonString());
        File.WriteAllText(path, candidate.ToJsonString());
        restored = false;
        change.Restore(null);
        if (!restored || File.Exists(journal)) throw new Exception("Interrupted DNS change did not recover.");
        Console.WriteLine("Verified Windows DNS profile validation and rollback after failed or interrupted certificate changes.");
    }
}
