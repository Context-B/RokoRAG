using System.Text.Json.Nodes;
using RokoRAG.Deploy;

// Exercise the packaged CPU image and its release-specific Python mounts in
// isolation, so a failed install can be narrowed to Docling or the full stack.
internal static class DoclingAcceptance
{
    internal static void Run(Commands commands, DeploymentProfile profile, string root)
    {
        var manifest = JsonNode.Parse(File.ReadAllText(Path.Combine(root, "release-manifest.json")))!;
        var deployment = Path.Combine(root, "deployment");
        var spec = JsonNode.Parse(File.ReadAllText(Path.Combine(deployment, "swarm", "stack.template.json")))!["services"]!["docling"]!;
        var image = (string)manifest["images"]!["docling"]!["cpu"]!["reference"]!;
        Console.WriteLine($"Checking {image} with 2 CPUs and 4096 MiB WSL memory.");
        commands.Wsl("pull", image);
        var entry = spec["command"]!.AsArray().Select(x => (string)x!).ToArray();
        const string name = "docling-test";
        var args = new List<string> { "run", "-d", "--name", name, "--entrypoint", entry[0],
            "-e", "DOCLING_SERVE_ENG_LOC_NUM_WORKERS=1", "-e", "DOCLING_DEVICE=cpu", "-e", "OMP_NUM_THREADS=1" };
        foreach (var variable in spec["environment"]!.AsObject())
            args.AddRange(["-e", $"{variable.Key}={variable.Value}"]);
        foreach (var mount in spec["volumes"]!.AsArray())
        {
            var parts = ((string)mount!).Split(':');
            var source = parts[0].StartsWith('/') ? "models" : Path.GetFullPath(Path.Combine(deployment, parts[0]));
            args.AddRange(["-v", $"{source}:{parts[1]}:ro"]);
        }
        var health = spec["healthcheck"]!;
        var probe = health["test"]!.AsArray().Skip(1).Select(x => "'" + ((string)x!).Replace("'", "'\"'\"'") + "'");
        args.AddRange(["--health-cmd", string.Join(' ', probe)]);
        foreach (var field in new[] { "interval", "timeout", "retries", "start_period" })
            args.AddRange(["--health-" + field.Replace('_', '-'), health[field]!.ToString()]);
        args.Add(image);
        args.AddRange(entry.Skip(1));
        commands.Wsl(args.ToArray());
        try { Runtime.WaitForContainer(profile, commands, name, false, null); }
        catch (ReadinessFailure error)
        {
            Console.Error.WriteLine(System.Text.Json.JsonSerializer.Serialize(error.Evidence));
            throw;
        }
        string result = commands.Wsl("exec", name, "sh", "-ec",
            "echo 'Docling acceptance marker' >/tmp/sample.md; curl -fsS --max-time 120 -F files=@/tmp/sample.md http://localhost:5001/v1/convert/file");
        if (JsonNode.Parse(result)?["document"]?["md_content"]?.ToString().Contains("Docling acceptance marker") != true)
            throw new InvalidDataException("The conversion response did not contain the source document text.");
        Console.WriteLine("Docling became healthy and converted a Markdown document.");
    }
}
