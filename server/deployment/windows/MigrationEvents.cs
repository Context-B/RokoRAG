using System.ComponentModel;
using System.Diagnostics;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace RokoRAG.Deploy;

// A lost observer must never take the migration down with it. Only a confirmed
// exit of the originally started container can complete this wait.
internal static class MigrationEvents
{
    internal const string Waiting = "Waiting for the SigNoz migration to finish";
    internal const string Reconnecting = "Reconnecting to the SigNoz migration";
    internal const string Unavailable = "Unable to confirm the SigNoz migration";
    internal static bool IsMonitoring(string? activity) => activity != null &&
        (activity.StartsWith(Waiting) || activity.StartsWith(Reconnecting) || activity.StartsWith(Unavailable));

    static string Signal(string session)
    {
        using var identity = WindowsIdentity.GetCurrent();
        return $@"Local\RokoRAG.MigrationCheck.{identity.User!.Value}.{session}";
    }

    internal static void CheckAgain(string session)
    {
        if (EventWaitHandle.TryOpenExisting(Signal(session), out var signal))
            using (signal) signal.Set();
    }

    internal static int? ExitCode(JsonNode item, string id)
    {
        if (item["Type"] == null || item["Action"] == null || item["Actor"]?["ID"] == null)
            throw new InvalidDataException("WSLC returned an incomplete lifecycle event.");
        if ((string?)item["Type"] != "container" || (string?)item["Actor"]?["ID"] != id ||
            (string?)item["Action"] != "die") return null;
        if (!int.TryParse((string?)item["Actor"]?["Attributes"]?["exitCode"], out int code))
            throw new InvalidDataException("The migration exit event was missing its exit code.");
        return code;
    }

    // WSLC streams one JSON object per line. Close only the observer when an exit
    // is confirmed or replay ends. A healthy live subscription has no time limit.
    internal static int? Listen(string session, string id, long since, bool replay, Action<long> observed)
    {
        var start = new ProcessStartInfo("wslc") { UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true };
        foreach (var arg in new[] { "--session", session, "events", "--since", since.ToString(),
            "--filter", "type=container", "--filter", $"container={id}", "--format", "json" }) start.ArgumentList.Add(arg);
        if (replay)
        {
            start.ArgumentList.Add("--until");
            start.ArgumentList.Add(DateTimeOffset.UtcNow.AddSeconds(1).ToUnixTimeSeconds().ToString());
        }
        using var process = Process.Start(start)!;
        using var deadline = new CancellationTokenSource();
        // Redirected Windows pipes can remain blocked in a read. Closing the
        // replay client also releases its pipe if the daemon never answers.
        void StopClient()
        {
            try { if (!process.HasExited) process.Kill(entireProcessTree: true); }
            catch (InvalidOperationException) when (process.HasExited) { }
        }
        using var cancelReplay = deadline.Token.Register(StopClient);
        if (replay) deadline.CancelAfter(TimeSpan.FromSeconds(10));
        var stderr = process.StandardError.BaseStream.CopyToAsync(Stream.Null);
        try
        {
            while (process.StandardOutput.ReadLineAsync(deadline.Token).AsTask().GetAwaiter().GetResult() is string line)
            {
                var item = JsonNode.Parse(line) ?? throw new InvalidDataException("Empty migration event.");
                if (ExitCode(item, id) is int code) return code;
                if ((string?)item["Type"] == "container" && (string?)item["Actor"]?["ID"] == id &&
                    (long?)item["timeNano"] is long time) observed(time / 1_000_000_000);
            }
            process.WaitForExitAsync(deadline.Token).GetAwaiter().GetResult();
            if (!replay || process.ExitCode != 0)
                throw new IOException($"WSLC event stream ended (exit {process.ExitCode}).");
            return null;
        }
        finally
        {
            StopClient();
            process.WaitForExit();
            stderr.GetAwaiter().GetResult();
        }
    }

    internal static int Wait(string session, string id, DateTimeOffset started, Action<string>? activity)
    {
        using var retry = new EventWaitHandle(false, EventResetMode.AutoReset, Signal(session));
        int? Inspect()
        {
            var bounded = new Commands(session, TimeSpan.FromSeconds(10));
            var container = JsonNode.Parse(bounded.Wsl("container", "inspect", id))?[0];
            var state = container?["State"];
            if ((string?)container?["Id"] != id || state == null) throw new IOException("Container identity unavailable.");
            if ((string?)state["Status"] == "exited" && (int?)state["ExitCode"] is int exit) return exit;
            if ((bool?)state["Running"] != true) throw new IOException("Container outcome unavailable.");
            return null;
        }
        return Monitor(id, started, activity, (cursor, replay, observed) => Listen(session, id, cursor, replay, observed),
            Inspect, delay => retry.WaitOne(delay));
    }

    internal static int Monitor(string id, DateTimeOffset started, Action<string>? activity,
        Func<long, bool, Action<long>, int?> listen, Func<int?> inspect, Action<TimeSpan> pause)
    {
        long cursor = started.ToUnixTimeSeconds();
        var last = started;
        void Report(string stage, string? detail = null) =>
            activity?.Invoke($"{stage}. Last observation {last.LocalDateTime:T}. Container {id}." + (detail == null ? "" : $" {detail}"));
        void Observe(long seconds)
        {
            if (seconds < cursor) return;
            last = DateTimeOffset.FromUnixTimeSeconds(seconds);
            cursor = seconds;
        }
        static bool ObserverFailure(Exception e) => e is IOException or InvalidOperationException or Win32Exception or
            JsonException or OperationCanceledException or TimeoutException or FormatException or InvalidDataException or
            InvalidCastException or ArgumentOutOfRangeException;

        int delay = 1;
        while (true)
        {
            Report(Waiting);
            try
            {
                if (listen(cursor, false, seconds => { Observe(seconds); Report(Waiting); }) is int exit) return exit;
                throw new IOException("WSLC event stream closed.");
            }
            catch (Exception e) when (ObserverFailure(e)) { Report(Reconnecting, e.Message); }
            pause(TimeSpan.FromSeconds(delay));
            delay = Math.Min(delay * 2, 30);

            // A quiet live stream has no deadline. Only a known gap needs replay
            // and, if history is unavailable, a single bounded state query.
            while (true)
            {
                try { if (listen(cursor, true, Observe) is int replayed) return replayed; }
                catch (Exception e) when (ObserverFailure(e)) { Report(Reconnecting, e.Message); }
                var before = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
                try
                {
                    if (inspect() is int exit) return exit;
                    Observe(before);
                    break;
                }
                catch (Exception e) when (ObserverFailure(e))
                {
                    Report(Unavailable, e.Message);
                    pause(Timeout.InfiniteTimeSpan);
                }
            }
        }
    }
}
