using System.Diagnostics;
using System.Text.Json.Nodes;

namespace RokoRAG.Deploy;

internal sealed class Commands(string session, TimeSpan? commandTimeout = null)
{
    // Process arguments are passed individually. Secret inputs only travel on stdin.
    public static string Run(string executable, IEnumerable<string> arguments, string? directory = null,
        string? input = null, bool interactive = false, TimeSpan? timeout = null)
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
        if (timeout.HasValue && !process.WaitForExit(timeout.Value))
        {
            process.Kill(entireProcessTree: true);
            throw new TimeoutException($"{executable} timed out during {string.Join(" ", arguments.Take(5))}.");
        }
        process.WaitForExit();
        if (process.ExitCode != 0)
            throw new InvalidOperationException($"{Path.GetFileName(executable)} failed ({process.ExitCode}): {error.Result.Trim()}");
        return output.Result.Trim();
    }

    public string Wsl(params string[] args) => Run("wslc", ["--session", session, .. args], timeout: commandTimeout);

    internal void Pull(string reference, string heading, Action<string>? progress) =>
        RunPull("wslc", ["--session", session, "image", "pull", reference], heading, progress);

    // Continuously drain both pipes. Publish only a rolling window at the Setup
    // polling cadence so layer updates do not each cause a durable status write.
    internal static void RunPull(string executable, string[] arguments, string heading, Action<string>? progress)
    {
        var start = new ProcessStartInfo(executable) { UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true };
        foreach (string argument in arguments) start.ArgumentList.Add(argument);
        using var process = Process.Start(start) ?? throw new IOException($"Could not start {executable}.");
        var lines = new Queue<string>();
        var errors = new Queue<string>();
        var elapsed = Stopwatch.StartNew();
        string? previous = null;
        async Task Drain(StreamReader reader, bool stderr)
        {
            var pending = new System.Text.StringBuilder();
            void PublishLine()
            {
                var raw = pending.ToString();
                pending.Clear();
                string line = System.Text.RegularExpressions.Regex.Replace(raw, @"\x1b\[[0-?]*[ -/]*[@-~]", "").Trim();
                if (line.Length == 0) return;
                lock (lines)
                {
                    lines.Enqueue(line);
                    if (lines.Count > 6) lines.Dequeue();
                    if (stderr)
                    {
                        errors.Enqueue(line);
                        if (errors.Count > 16) errors.Dequeue();
                    }
                }
            }
            // CR-only terminal redraws must surface immediately, even if the next byte is minutes away.
            char[] chunk = new char[2048];
            int count;
            while ((count = await reader.ReadAsync(chunk.AsMemory()).ConfigureAwait(false)) != 0)
                for (int i = 0; i < count; i++)
                {
                    if (chunk[i] is '\r' or '\n') PublishLine();
                    else if (pending.Length < 512) pending.Append(chunk[i]);
                }
            PublishLine();
        }
        void Report()
        {
            if (progress == null) return;
            string tail;
            lock (lines) tail = string.Join("\n", lines);
            var duration = elapsed.Elapsed;
            string snapshot = $"{heading} · {(int)duration.TotalMinutes}:{duration.Seconds:00} elapsed" +
                (tail.Length == 0 ? "" : "\n" + tail);
            if (snapshot != previous) progress(snapshot);
            previous = snapshot;
        }
        try
        {
            var done = Task.WhenAll(Drain(process.StandardOutput, false), Drain(process.StandardError, true), process.WaitForExitAsync());
            Report();
            while (!done.Wait(TimeSpan.FromMilliseconds(700))) Report();
            Report();
            if (process.ExitCode != 0)
                throw new InvalidOperationException($"{Path.GetFileName(executable)} failed ({process.ExitCode}): {string.Join("\n", errors.Count > 0 ? errors : lines)}");
        }
        finally
        {
            if (!process.HasExited) process.Kill(entireProcessTree: true);
        }
    }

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
        Run("wslc", ["--session", session, .. args], input: input, timeout: commandTimeout);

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
