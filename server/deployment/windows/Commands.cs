using System.Diagnostics;
using System.Text.Json.Nodes;

namespace RokoRAG.Deploy;

internal sealed class Commands(string session)
{
    // Process arguments are passed individually. Secret inputs only travel on stdin.
    public static string Run(string executable, IEnumerable<string> arguments, string? directory = null,
        string? input = null, bool interactive = false)
    {
        var start = new ProcessStartInfo(executable)
        {
            UseShellExecute = false,
            CreateNoWindow = !interactive,
            WorkingDirectory = directory ?? Environment.CurrentDirectory,
            RedirectStandardOutput = !interactive,
            RedirectStandardError = !interactive,
            RedirectStandardInput = input != null
        };
        foreach (string arg in arguments) start.ArgumentList.Add(arg);
        using var process = Process.Start(start) ?? throw new IOException($"Could not start {executable}.");
        if (interactive)
        {
            process.WaitForExit();
            if (process.ExitCode != 0) throw new InvalidOperationException($"{executable} exited with {process.ExitCode}.");
            return "";
        }
        var output = process.StandardOutput.ReadToEndAsync();
        var error = process.StandardError.ReadToEndAsync();
        if (input != null) { process.StandardInput.Write(input); process.StandardInput.Close(); }
        process.WaitForExit();
        if (process.ExitCode != 0)
            throw new InvalidOperationException($"{Path.GetFileName(executable)} failed ({process.ExitCode}): {error.Result.Trim()}");
        return output.Result.Trim();
    }

    public string Wsl(params string[] args) => Run("wslc", ["--session", session, .. args]);

    // A broken session must not hold up cleanup. Drain both pipes, keeping only
    // their tails because container logs may contain very long individual lines.
    internal string? Diagnostic(params string[] args)
    {
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(3));
        var start = new ProcessStartInfo("wslc") { UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true };
        foreach (var arg in new[] { "--session", session }.Concat(args)) start.ArgumentList.Add(arg);
        using var process = Process.Start(start)!;
        async Task<string> Tail(StreamReader reader)
        {
            var tail = "";
            char[] buffer = new char[2048];
            int count;
            while ((count = await reader.ReadAsync(buffer.AsMemory(), deadline.Token)) > 0)
            {
                tail += new string(buffer, 0, count);
                if (tail.Length > 8192) tail = tail[^8192..];
            }
            return tail;
        }
        try
        {
            var streams = Task.WhenAll(Tail(process.StandardOutput), Tail(process.StandardError));
            process.WaitForExitAsync(deadline.Token).GetAwaiter().GetResult();
            var output = streams.GetAwaiter().GetResult();
            return process.ExitCode == 0 ? string.Join("\n", output).Trim() : null;
        }
        catch (OperationCanceledException)
        {
            if (!process.HasExited) process.Kill(entireProcessTree: true);
            return null;
        }
    }
    public string WslWithInput(string input, params string[] args) =>
        Run("wslc", ["--session", session, .. args], input: input);

    public JsonObject? Inspect(string kind, string name)
    {
        // List first so permission and connection failures cannot be mistaken for absence.
        string listing = kind == "container" ? Wsl(kind, "list", "--all", "--format", "json") : Wsl(kind, "list", "--format", "json");
        foreach (var line in listing.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries))
        {
            var item = JsonNode.Parse(line)!;
            if ((string?)(item["Name"] ?? item["Names"]) == name)
                return JsonNode.Parse(Wsl(kind, "inspect", name))![0]!.AsObject();
        }
        return null;
    }
}
