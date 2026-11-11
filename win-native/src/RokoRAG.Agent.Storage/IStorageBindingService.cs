// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

public interface IStorageBindingService
{
    // Represents the underlying operation, not a caller's bounded wait for it.
    ValueTask<StorageSourceStatus> ProbeAsync(StorageSource source, CancellationToken cancellationToken);
    ValueTask ReleaseAsync(StorageSource source, CancellationToken cancellationToken);
}
