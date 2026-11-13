using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Host;

public sealed class AuditLifecycle(AuditTrail audit) : BackgroundService
{
    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        audit.TryRecord(AuditAction.Started, null, "observed", "NATIVE_STARTED");
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(30));
        try
        {
            while (await timer.WaitForNextTickAsync(stoppingToken)) audit.FlushDenials();
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested) { }
        finally
        {
            audit.FlushDenials();
            audit.TryRecord(AuditAction.Stopped, null, "observed", "NATIVE_STOPPED");
        }
    }
}
