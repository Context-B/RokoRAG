// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

/// <summary>
/// Holds the controller-owned root snapshot for this Agent process. The snapshot
/// is deliberately volatile: a paired RokoRAG controller must hydrate it after
/// every Agent start, so loss of local Agent files cannot lose source identity.
/// </summary>
public sealed class InMemoryStorageSourceRepository(
    Guid agentInstanceId,
    IReadOnlyList<StorageSource>? migrationSources = null,
    Action? migrationCompleted = null) : IStorageSourceRepository
{
    private readonly SemaphoreSlim writer = new(1, 1);
    private StorageSourceSnapshot snapshot = new(agentInstanceId, 0, migrationSources?.ToArray() ?? []);

    public bool IsHydrated { get; private set; }

    public ValueTask InitializeAsync(CancellationToken cancellationToken)
    {
        if (agentInstanceId == Guid.Empty)
            throw new StorageStateUnavailableException("Agent instance UUID is missing.");
        return ValueTask.CompletedTask;
    }

    public async ValueTask<StorageSourceSnapshot> GetSnapshotAsync(CancellationToken cancellationToken)
    {
        await writer.WaitAsync(cancellationToken);
        try { return Clone(snapshot); }
        finally { writer.Release(); }
    }

    public async ValueTask<StorageSource> AddAsync(StorageSource source,
        ulong expectedConfigurationRevision, CancellationToken cancellationToken)
    {
        await writer.WaitAsync(cancellationToken);
        try
        {
            if (snapshot.ConfigurationRevision != expectedConfigurationRevision)
                throw new StorageSourceConflictException("The Agent configuration changed after it was loaded.");
            if (snapshot.Sources.Any(item => item.SourceId == source.SourceId))
                throw new StorageSourceConflictException("The source UUID already exists.");
            StorageSource normalized = StorageSourceValidation.NormalizeAndValidate(source);
            snapshot = new(agentInstanceId, snapshot.ConfigurationRevision + 1,
                [.. snapshot.Sources, normalized]);
            IsHydrated = true;
            return normalized;
        }
        finally { writer.Release(); }
    }

    public async ValueTask<StorageSource> ReplaceAsync(StorageSource source,
        ulong expectedSourceRevision, CancellationToken cancellationToken)
    {
        await writer.WaitAsync(cancellationToken);
        try
        {
            int index = snapshot.Sources.Select((item, position) => (item, position))
                .Where(pair => pair.item.SourceId == source.SourceId)
                .Select(pair => pair.position).DefaultIfEmpty(-1).Single();
            if (index < 0) throw new StorageSourceNotFoundException(source.SourceId);
            if (snapshot.Sources[index].Revision != expectedSourceRevision)
                throw new StorageSourceConflictException("The storage source changed after it was loaded.");
            StorageSource normalized = StorageSourceValidation.NormalizeAndValidate(source);
            StorageSource[] sources = [.. snapshot.Sources];
            sources[index] = normalized;
            snapshot = new(agentInstanceId, snapshot.ConfigurationRevision, sources);
            return normalized;
        }
        finally { writer.Release(); }
    }

    public async ValueTask<StorageSourceSnapshot> ApplyConfigurationAsync(ulong configurationRevision,
        IReadOnlyList<StorageSource> sources, CancellationToken cancellationToken)
    {
        await writer.WaitAsync(cancellationToken);
        try
        {
            if (IsHydrated && configurationRevision < snapshot.ConfigurationRevision)
                throw new StorageSourceConflictException("The desired configuration revision is stale.");
            StorageSource[] normalized = sources.Select(StorageSourceValidation.NormalizeAndValidate).ToArray();
            if (normalized.Select(item => item.SourceId).Distinct().Count() != normalized.Length)
                throw new StorageSourceValidationException("The desired configuration contains duplicate source UUIDs.");
            if (IsHydrated && configurationRevision == snapshot.ConfigurationRevision &&
                !SameConfiguration(snapshot.Sources, normalized))
                throw new StorageSourceConflictException(
                    "The desired configuration differs from the snapshot already applied at this revision.");
            if (!IsHydrated || configurationRevision > snapshot.ConfigurationRevision)
                snapshot = new(agentInstanceId, configurationRevision, normalized);
            migrationCompleted?.Invoke();
            IsHydrated = true;
            return Clone(snapshot);
        }
        finally { writer.Release(); }
    }

    private static StorageSourceSnapshot Clone(StorageSourceSnapshot value) =>
        new(value.AgentInstanceId, value.ConfigurationRevision, value.Sources.ToArray());

    private static bool SameConfiguration(
        IReadOnlyList<StorageSource> current,
        IReadOnlyList<StorageSource> requested)
    {
        if (current.Count != requested.Count) return false;
        Dictionary<Guid, StorageSource> byId = current.ToDictionary(source => source.SourceId);
        return requested.All(source => byId.TryGetValue(source.SourceId, out StorageSource? existing) &&
            existing.DisplayName == source.DisplayName &&
            existing.Provider == source.Provider &&
            existing.LocatorKind == source.LocatorKind &&
            existing.ConfiguredPath == source.ConfiguredPath &&
            existing.AuthenticationMode == source.AuthenticationMode &&
            existing.CredentialId == source.CredentialId &&
            existing.Revision == source.Revision &&
            DesiredActive(existing) == DesiredActive(source));
    }

    private static bool DesiredActive(StorageSource source) =>
        source.Lifecycle != StorageSourceLifecycle.Inactive;
}
