// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

public interface IStorageSourceRepository
{
    bool IsHydrated { get; }

    ValueTask InitializeAsync(CancellationToken cancellationToken);

    ValueTask<StorageSourceSnapshot> GetSnapshotAsync(
        CancellationToken cancellationToken);

    ValueTask<StorageSource> AddAsync(
        StorageSource source,
        ulong expectedConfigurationRevision,
        CancellationToken cancellationToken);

    ValueTask<StorageSource> ReplaceAsync(
        StorageSource source,
        ulong expectedSourceRevision,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceSnapshot> ApplyConfigurationAsync(
        ulong configurationRevision,
        IReadOnlyList<StorageSource> sources,
        CancellationToken cancellationToken);
}

public interface IStorageSourceCatalog
{
    bool IsHydrated { get; }

    ValueTask<IReadOnlyList<StorageSourceView>> ListAsync(
        bool includeRemoved,
        CancellationToken cancellationToken);

    ValueTask<StorageSourceView?> FindAsync(
        Guid sourceId,
        CancellationToken cancellationToken);
}
