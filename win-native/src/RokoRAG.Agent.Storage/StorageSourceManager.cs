// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Extensions.Logging;

namespace RokoRAG.Agent.Storage;

public interface IStorageSourceManager : IStorageSourceCatalog
{
    ValueTask<IReadOnlyList<StorageSourceView>> ApplyConfigurationAsync(
        ulong configurationRevision,
        IReadOnlyList<DesiredStorageSource> sources,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView> CreateAsync(
        CreateStorageSource command,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView> UpdateAsync(
        UpdateStorageSource command,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView> ProbeAsync(
        Guid sourceId,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView> ActivateAsync(
        Guid sourceId,
        ulong expectedRevision,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView> DeactivateAsync(
        Guid sourceId,
        ulong expectedRevision,
        CancellationToken cancellationToken);

    ValueTask<StorageSource> RemoveAsync(
        Guid sourceId,
        ulong expectedRevision,
        CancellationToken cancellationToken);

    ValueTask MarkDisconnectedAsync(Guid sourceId, string reasonCode);
}

public sealed class StorageSourceManager(
    IStorageSourceRepository repository,
    IStorageBindingService bindingService,
    ILogger<StorageSourceManager> logger,
    TimeSpan? callerTimeout = null) : IStorageSourceManager
{
    private readonly SemaphoreSlim gate = new(1, 1);
    private readonly Dictionary<Guid, Task<StorageSourceStatus>> probes = [];
    private readonly Dictionary<Guid, Task<StorageSourceView>> activations = [];
    private readonly TimeSpan waitTimeout = callerTimeout ?? TimeSpan.FromSeconds(5);
    public bool IsHydrated => repository.IsHydrated;

    public async ValueTask<IReadOnlyList<StorageSourceView>> ApplyConfigurationAsync(
        ulong configurationRevision,
        IReadOnlyList<DesiredStorageSource> desired,
        CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            StorageSourceSnapshot current = await repository.GetSnapshotAsync(cancellationToken);
            Dictionary<Guid, StorageSource> existing = current.Sources.ToDictionary(source => source.SourceId);
            List<StorageSource> applied = [];
            foreach (DesiredStorageSource item in desired)
            {
                StorageSource candidate = StorageSourceValidation.NormalizeAndValidate(new(
                    item.SourceId, item.DisplayName, item.Provider, item.LocatorKind,
                    item.ConfiguredPath, item.AuthenticationMode, item.CredentialId,
                    item.Revision, item.DesiredActive ? StorageSourceLifecycle.Pending : StorageSourceLifecycle.Inactive));
                if (existing.TryGetValue(item.SourceId, out StorageSource? prior) &&
                    SameDesiredConfiguration(prior, candidate))
                    candidate = prior;
                applied.Add(candidate);
            }

            StorageSourceSnapshot snapshot = await repository.ApplyConfigurationAsync(
                configurationRevision, applied, cancellationToken);
            Dictionary<Guid, StorageSource> appliedById = snapshot.Sources.ToDictionary(source => source.SourceId);
            HashSet<Guid> retained = snapshot.Sources.Select(source => source.SourceId).ToHashSet();
            foreach (StorageSource removed in current.Sources.Where(source => !retained.Contains(source.SourceId)))
                await bindingService.ReleaseAsync(removed, CancellationToken.None);
            foreach (StorageSource previous in current.Sources.Where(source =>
                         appliedById.TryGetValue(source.SourceId, out StorageSource? next) &&
                         RequiresRelease(source, next)))
                await bindingService.ReleaseAsync(previous, CancellationToken.None);
            foreach (StorageSource source in snapshot.Sources.Where(source => source.Lifecycle == StorageSourceLifecycle.Pending))
                if (!activations.ContainsKey(source.SourceId)) _ = StartActivation(source);
            return snapshot.Sources.Select(source => new StorageSourceView(source, null)).ToArray();
        }
        finally { gate.Release(); }
    }

    private static bool RequiresRelease(StorageSource previous, StorageSource next) =>
        (previous.Lifecycle is StorageSourceLifecycle.Active or StorageSourceLifecycle.Pending &&
         next.Lifecycle == StorageSourceLifecycle.Inactive) ||
        previous.Provider != next.Provider ||
        previous.LocatorKind != next.LocatorKind ||
        previous.ConfiguredPath != next.ConfiguredPath ||
        previous.AuthenticationMode != next.AuthenticationMode ||
        previous.CredentialId != next.CredentialId;

    // Called once at host startup, before any request can start a new operation.
    public async Task RecoverAsync(CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            foreach (StorageSource source in (await repository.GetSnapshotAsync(cancellationToken)).Sources)
            {
                bool recover = source.Lifecycle is StorageSourceLifecycle.Active or StorageSourceLifecycle.Pending ||
                    (source.Lifecycle == StorageSourceLifecycle.Failed &&
                     source.ActivationReasonCode is "RESTART_REQUIRES_ACTIVATION" or "ACTIVATION_INTERRUPTED");
                if (!recover) continue;
                StorageSource pending = await repository.ReplaceAsync(source with
                {
                    Lifecycle = StorageSourceLifecycle.Pending,
                    ActivationReasonCode = null,
                    Revision = source.Revision + 1
                }, source.Revision, cancellationToken);
                _ = StartActivation(pending);
            }
        }
        finally { gate.Release(); }
    }

    public async ValueTask<IReadOnlyList<StorageSourceView>> ListAsync(bool includeRemoved, CancellationToken cancellationToken) =>
        (await repository.GetSnapshotAsync(cancellationToken)).Sources
            .Where(source => includeRemoved || source.Lifecycle != StorageSourceLifecycle.Removed)
            .Select(source => new StorageSourceView(source, null)).ToArray();

    public async ValueTask<StorageSourceView?> FindAsync(Guid sourceId, CancellationToken cancellationToken)
    {
        StorageSource? source = (await repository.GetSnapshotAsync(cancellationToken)).Sources.FirstOrDefault(s => s.SourceId == sourceId);
        return source is null ? null : new(source, null);
    }

    public async ValueTask<StorageSourceView> CreateAsync(CreateStorageSource command, CancellationToken cancellationToken)
    {
        StorageSource source = StorageSourceValidation.NormalizeAndValidate(new(Guid.NewGuid(), command.DisplayName,
            command.Provider, command.LocatorKind, command.ConfiguredPath, command.AuthenticationMode,
            command.CredentialId, 1, StorageSourceLifecycle.Inactive));
        return new(await repository.AddAsync(source, command.ExpectedConfigurationRevision, cancellationToken), null);
    }

    public async ValueTask<StorageSourceView> UpdateAsync(UpdateStorageSource command, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            StorageSource existing = await RequireSourceAsync(command.SourceId, cancellationToken);
            EnsureNotRemoved(existing);
            bool changesConnection = command.Provider is not null || command.LocatorKind is not null ||
                command.ConfiguredPath is not null || command.AuthenticationMode is not null || command.ReplaceCredentialId;
            if (existing.Lifecycle == StorageSourceLifecycle.Pending ||
                (changesConnection && (existing.Lifecycle == StorageSourceLifecycle.Active || probes.ContainsKey(existing.SourceId))))
                throw new StorageSourcePreconditionException("Deactivate the source and wait for its outstanding probe before changing connection properties; pending activation cannot be edited.");
            StorageSource updated = StorageSourceValidation.NormalizeAndValidate(existing with
            {
                DisplayName = command.DisplayName ?? existing.DisplayName,
                Provider = command.Provider ?? existing.Provider,
                LocatorKind = command.LocatorKind ?? existing.LocatorKind,
                ConfiguredPath = command.ConfiguredPath ?? existing.ConfiguredPath,
                AuthenticationMode = command.AuthenticationMode ?? existing.AuthenticationMode,
                CredentialId = command.ReplaceCredentialId ? command.CredentialId : existing.CredentialId,
                Revision = existing.Revision + 1,
                ActivationReasonCode = changesConnection ? null : existing.ActivationReasonCode
            });
            return new(await repository.ReplaceAsync(updated, command.ExpectedSourceRevision, cancellationToken), null);
        }
        finally { gate.Release(); }
    }

    public async ValueTask<StorageSourceView> ProbeAsync(Guid sourceId, CancellationToken cancellationToken)
    {
        Task<StorageSourceStatus> probe;
        StorageSource source;
        await gate.WaitAsync(cancellationToken);
        try
        {
            source = await RequireSourceAsync(sourceId, cancellationToken);
            EnsureNotRemoved(source);
            probe = StartProbe(source);
        }
        finally { gate.Release(); }
        StorageSourceStatus status;
        try { status = await probe.WaitAsync(waitTimeout, cancellationToken); }
        catch (TimeoutException) { status = Status(StorageHealth.Unknown, "PROBE_TIMED_OUT"); }
        // The source/revision identifies the configuration that was actually probed.
        return new(source, status);
    }

    public async ValueTask<StorageSourceView> ActivateAsync(Guid sourceId, ulong expectedRevision, CancellationToken cancellationToken)
    {
        Task<StorageSourceView> activation;
        await gate.WaitAsync(cancellationToken);
        try
        {
            StorageSource source = await RequireSourceAsync(sourceId, cancellationToken);
            EnsureNotRemoved(source);
            CheckRevision(source, expectedRevision);
            if (source.Lifecycle == StorageSourceLifecycle.Active) return new(source, null);
            if (source.Lifecycle == StorageSourceLifecycle.Pending)
            {
                if (!activations.TryGetValue(sourceId, out activation!))
                    throw new StorageSourcePreconditionException("Activation is no longer running; deactivate and retry.");
            }
            else
            {
                if (activations.ContainsKey(sourceId))
                    throw new StorageSourcePreconditionException("The previous activation is still finishing; wait before retrying.");
                StorageSource pending = await repository.ReplaceAsync(source with
                {
                    Lifecycle = StorageSourceLifecycle.Pending, Revision = source.Revision + 1, ActivationReasonCode = null
                }, source.Revision, cancellationToken);
                activation = StartActivation(pending);
            }
        }
        finally { gate.Release(); }
        try { return await activation.WaitAsync(waitTimeout, cancellationToken); }
        catch (TimeoutException)
        {
            return new(await RequireSourceAsync(sourceId, cancellationToken), Status(StorageHealth.Unknown, "PROBE_TIMED_OUT"));
        }
    }

    public async ValueTask<StorageSourceView> DeactivateAsync(Guid sourceId, ulong expectedRevision, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            StorageSource source = await RequireSourceAsync(sourceId, cancellationToken);
            EnsureNotRemoved(source);
            CheckRevision(source, expectedRevision);
            if (source.Lifecycle != StorageSourceLifecycle.Inactive)
                source = await repository.ReplaceAsync(source with
                {
                    Lifecycle = StorageSourceLifecycle.Inactive, Revision = source.Revision + 1, ActivationReasonCode = null
                }, source.Revision, cancellationToken);
            await bindingService.ReleaseAsync(source, CancellationToken.None);
            return new(source, null);
        }
        finally { gate.Release(); }
    }

    public async ValueTask<StorageSource> RemoveAsync(Guid sourceId, ulong expectedRevision, CancellationToken cancellationToken)
    {
        await gate.WaitAsync(cancellationToken);
        try
        {
            StorageSource source = await RequireSourceAsync(sourceId, cancellationToken);
            if (source.Lifecycle == StorageSourceLifecycle.Removed) return source;
            StorageSource removed = await repository.ReplaceAsync(source with
            {
                Lifecycle = StorageSourceLifecycle.Removed, Revision = source.Revision + 1, ActivationReasonCode = null
            }, expectedRevision, cancellationToken);
            await bindingService.ReleaseAsync(source, CancellationToken.None);
            return removed;
        }
        finally { gate.Release(); }
    }

    public async ValueTask MarkDisconnectedAsync(Guid sourceId, string reasonCode)
    {
        await gate.WaitAsync();
        try
        {
            StorageSource source = await RequireSourceAsync(sourceId, CancellationToken.None);
            if (source.Lifecycle is StorageSourceLifecycle.Active or StorageSourceLifecycle.Pending)
                await repository.ReplaceAsync(source with
                {
                    Lifecycle = StorageSourceLifecycle.Failed,
                    ActivationReasonCode = reasonCode
                }, source.Revision, CancellationToken.None);
            await bindingService.ReleaseAsync(source, CancellationToken.None);
        }
        finally { gate.Release(); }
    }

    // Called under gate; startup schedules every source without waiting for network I/O.
    private Task<StorageSourceView> StartActivation(StorageSource pending)
    {
        TaskCompletionSource<StorageSourceView> completion = new(TaskCreationOptions.RunContinuationsAsynchronously);
        activations.Add(pending.SourceId, completion.Task);
        _ = CompleteActivationAsync(pending, StartProbe(pending), completion);
        return completion.Task;
    }

    // Accessed only under gate. Clear before publishing completion, so completed results are never cached.
    private Task<StorageSourceStatus> StartProbe(StorageSource source)
    {
        if (probes.TryGetValue(source.SourceId, out Task<StorageSourceStatus>? running)) return running;
        TaskCompletionSource<StorageSourceStatus> completion = new(TaskCreationOptions.RunContinuationsAsynchronously);
        probes.Add(source.SourceId, completion.Task);
        _ = Task.Run(() => RunProbeAsync(source, completion));
        return completion.Task;
    }

    private async Task RunProbeAsync(StorageSource source, TaskCompletionSource<StorageSourceStatus> completion)
    {
        StorageSourceStatus result;
        try { result = await bindingService.ProbeAsync(source, CancellationToken.None); }
        catch (Exception error)
        {
            logger.LogError("Storage probe failed for {SourceId}: {ErrorType}", source.SourceId, error.GetType().Name);
            result = Status(StorageHealth.Error, "PROVIDER_ERROR");
        }
        await gate.WaitAsync();
        try { probes.Remove(source.SourceId); completion.SetResult(result); }
        finally { gate.Release(); }
    }

    private async Task CompleteActivationAsync(StorageSource pending, Task<StorageSourceStatus> probe,
        TaskCompletionSource<StorageSourceView> completion)
    {
        StorageSourceStatus result = await probe;
        await gate.WaitAsync();
        try
        {
            StorageSource current = await RequireSourceAsync(pending.SourceId, CancellationToken.None);
            if (current.Lifecycle == StorageSourceLifecycle.Pending && current.Revision == pending.Revision)
            {
                current = await repository.ReplaceAsync(current with
                {
                    Lifecycle = result.Health == StorageHealth.Healthy ? StorageSourceLifecycle.Active : StorageSourceLifecycle.Failed,
                    ActivationReasonCode = result.Health == StorageHealth.Healthy ? null : result.ReasonCode,
                }, current.Revision, CancellationToken.None);
                completion.SetResult(new(current, result));
            }
            else completion.SetResult(new(current, Status(StorageHealth.Unknown, "ACTIVATION_SUPERSEDED")));
        }
        catch (Exception error)
        {
            logger.LogError("Activation persistence failed for {SourceId}: {ErrorType}", pending.SourceId, error.GetType().Name);
            completion.SetResult(new(pending, Status(StorageHealth.Error, "ACTIVATION_STATE_UNAVAILABLE")));
        }
        finally { activations.Remove(pending.SourceId); gate.Release(); }
    }

    private static StorageSourceStatus Status(StorageHealth health, string reason) => new(health, reason, null, null, DateTimeOffset.UtcNow);
    private async ValueTask<StorageSource> RequireSourceAsync(Guid sourceId, CancellationToken cancellationToken) =>
        (await repository.GetSnapshotAsync(cancellationToken)).Sources.FirstOrDefault(source => source.SourceId == sourceId)
        ?? throw new StorageSourceNotFoundException(sourceId);
    private static void CheckRevision(StorageSource source, ulong expected)
    {
        if (source.Revision != expected) throw new StorageSourceConflictException("The storage source changed after it was loaded.");
    }
    private static void EnsureNotRemoved(StorageSource source)
    {
        if (source.Lifecycle == StorageSourceLifecycle.Removed) throw new StorageSourcePreconditionException("The storage source was removed.");
    }

    private static bool SameDesiredConfiguration(StorageSource current, StorageSource desired) =>
        current.SourceId == desired.SourceId && current.DisplayName == desired.DisplayName &&
        current.Provider == desired.Provider && current.LocatorKind == desired.LocatorKind &&
        current.ConfiguredPath == desired.ConfiguredPath &&
        current.AuthenticationMode == desired.AuthenticationMode &&
        current.CredentialId == desired.CredentialId && current.Revision == desired.Revision &&
        (desired.Lifecycle == StorageSourceLifecycle.Pending || current.Lifecycle == StorageSourceLifecycle.Inactive);
}
