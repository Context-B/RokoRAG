using RokoRAG.Agent.Host;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class CertificateExpiryTests
{
    private sealed class Clock : TimeProvider
    {
        public DateTimeOffset Now = DateTimeOffset.UtcNow;
        public override DateTimeOffset GetUtcNow() => Now;
    }

    // Long lived certificate waits in bounds and aborts at actual expiry.
    [Fact]
    public async Task LongLivedCertificateWaitsInBoundsAndAbortsAtActualExpiry()
    {
        var clock = new Clock();
        var end = clock.Now.AddDays(90);
        int waits = 0, aborted = 0;
        await CertificateExpiry.WatchAsync(end, () => aborted++, clock, CancellationToken.None,
            (duration, _) =>
            {
                Assert.Equal(0, aborted);
                Assert.InRange(duration, TimeSpan.FromTicks(1), TimeSpan.FromMinutes(1));
                if (++waits == 1) clock.Now = end.AddSeconds(-2);
                else { Assert.Equal(TimeSpan.FromSeconds(2), duration); clock.Now = end; }
                return Task.CompletedTask;
            });
        Assert.Equal(2, waits);
        Assert.Equal(1, aborted);
    }

    // Request completion cancels pending wait without aborting connection.
    [Fact]
    public async Task RequestCompletionCancelsPendingWaitWithoutAbortingConnection()
    {
        var clock = new Clock();
        using var stop = new CancellationTokenSource();
        int aborted = 0;
        var monitor = CertificateExpiry.WatchAsync(clock.Now.AddDays(90), () => aborted++, clock, stop.Token);
        Assert.False(monitor.IsCompleted);
        await stop.CancelAsync();
        await monitor.WaitAsync(TimeSpan.FromSeconds(5));
        Assert.Equal(0, aborted);
    }

    // Expired certificate aborts without starting timer.
    [Fact]
    public async Task ExpiredCertificateAbortsWithoutStartingTimer()
    {
        var clock = new Clock();
        int aborted = 0;
        await CertificateExpiry.WatchAsync(clock.Now, () => aborted++, clock, CancellationToken.None,
            (_, _) => throw new Exception("Expired identity must not wait"));
        Assert.Equal(1, aborted);
    }
}
