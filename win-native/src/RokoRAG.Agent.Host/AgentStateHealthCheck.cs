// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Extensions.Diagnostics.HealthChecks;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Host;

public sealed class AgentStateHealthCheck(IStorageSourceRepository repository) : IHealthCheck
{
    public async Task<HealthCheckResult> CheckHealthAsync(
        HealthCheckContext context,
        CancellationToken cancellationToken = default)
    {
        try
        {
            StorageSourceSnapshot snapshot = await repository.GetSnapshotAsync(cancellationToken);
            return snapshot.AgentInstanceId == Guid.Empty
                ? HealthCheckResult.Unhealthy("The Agent instance UUID is unavailable.")
                : HealthCheckResult.Healthy("The Agent state repository is ready.");
        }
        catch (Exception error) when (
            error is StorageStateUnavailableException or IOException or UnauthorizedAccessException)
        {
            return HealthCheckResult.Unhealthy(
                "The Agent state repository is unavailable.",
                error);
        }
    }
}
