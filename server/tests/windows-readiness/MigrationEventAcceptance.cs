using System.Text.Json.Nodes;
using RokoRAG.Deploy;

// Exercise the migration observer independently of ClickHouse. The live fixture
// owns its WSLC session and can safely drop the listener while a real job runs.
internal static class MigrationEventAcceptance
{
    internal static void Reconnect()
    {
        const string id = "first-container";
        JsonNode Event(string actor, string code) => new JsonObject { ["Type"] = "container", ["Action"] = "die",
            ["Actor"] = new JsonObject { ["ID"] = actor, ["Attributes"] = new JsonObject { ["exitCode"] = code } } };
        if (MigrationEvents.ExitCode(Event("replacement", "0"), id) != null ||
            MigrationEvents.ExitCode(Event(id, "7"), id) != 7) throw new Exception("Incorrect migration event identity or exit code.");
        try { MigrationEvents.ExitCode(Event(id, "?"), id); throw new Exception("Accepted malformed exit event."); }
        catch (InvalidDataException) { }
        foreach (bool historyAvailable in new[] { true, false })
        {
            int inspections = 0, replays = 0, manualChecks = 0;
            var reports = new List<string>();
            var began = DateTimeOffset.UtcNow.AddMinutes(-46);
            var observed = began.ToUnixTimeSeconds() + 1;
            int? Listen(long cursor, bool replay, Action<long> observe)
            {
                if (!replay)
                {
                    observe(observed);
                    observe(observed); // Duplicate delivery before disconnect.
                    throw new IOException("Disconnected immediately before exit.");
                }
                if (cursor != observed) throw new Exception("Lost the event replay cursor.");
                replays++;
                return historyAvailable || manualChecks > 0 ? 0 : null;
            }
            int result = MigrationEvents.Monitor(id, began, reports.Add, Listen,
                () => { inspections++; throw new TimeoutException("Status unavailable"); },
                delay => { if (delay == Timeout.InfiniteTimeSpan) manualChecks++; });
            if (result != 0 || inspections != (historyAvailable ? 0 : 1) || replays != (historyAvailable ? 1 : 2) ||
                reports.Any(m => m.StartsWith(MigrationEvents.Unavailable)) == historyAvailable)
                throw new Exception("Monitoring failed to recover the original migration outcome.");
        }
        Console.WriteLine("Verified exact identity, replay after disconnect, and manual recovery after inspect timeout.");
    }

    internal static async Task Live(string name, Commands commands, string probeImage)
    {
        commands.Wsl("pull", probeImage);
        // Disconnect on the first real lifecycle event. The job exits
        // while the listener is offline, and historical replay must suffice.
        string original = commands.Wsl("create", probeImage, "sh", "-c", "sleep 1; exit 0");
        var began = DateTimeOffset.UtcNow;
        commands.Wsl("start", original);
        int recovered = MigrationEvents.Monitor(original, began, Console.WriteLine,
            (cursor, replay, observe) => MigrationEvents.Listen(name, original, cursor, replay, seconds =>
            {
                observe(seconds);
                if (!replay) throw new IOException("Fixture disconnected the observer.");
            }), () => throw new Exception("Missed the exit during replay."), _ => Thread.Sleep(1500));
        if (recovered != 0) throw new Exception("Failed to recover original exit.");
        foreach (var (duration, exit) in new[] { (0, 7), (305, 0) })
        {
            string id = commands.Wsl("create", probeImage, "sh", "-c", $"sleep {duration}; exit {exit}");
            var since = DateTimeOffset.UtcNow;
            commands.Wsl("start", id);
            var outcome = Task.Run(() => MigrationEvents.Wait(name, id, since, Console.WriteLine));
            if (await outcome.WaitAsync(TimeSpan.FromSeconds(duration + 40)) != exit)
                throw new Exception("Wrong exit code from migration event.");
        }
        Console.WriteLine("Verified a fast nonzero exit and a quiet migration exceeding five minutes.");
    }
}
