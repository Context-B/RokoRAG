namespace RokoRAG.Agent.Host;

/// <summary>Recheck wall-clock expiry without scheduling an unbounded timer.</summary>
public static class CertificateExpiry
{
    public static async Task WatchAsync(DateTimeOffset notAfter, Action abort, TimeProvider clock,
        CancellationToken stoppingToken, Func<TimeSpan, CancellationToken, Task>? delay = null)
    {
        delay ??= (duration, token) => Task.Delay(duration, clock, token);
        try
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                var remaining = notAfter - clock.GetUtcNow();
                if (remaining <= TimeSpan.Zero) { abort(); return; }
                // Also detect wall-clock adjustments during a long-lived stream.
                await delay(remaining < TimeSpan.FromMinutes(1) ? remaining : TimeSpan.FromMinutes(1), stoppingToken);
            }
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { }
    }
}
