// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class StorageChangeMonitorTests
{
    // Streams lightweight file change with stable source identity.
    [Fact]
    public async Task Streams_lightweight_file_change_with_stable_source_identity()
    {
        if (!OperatingSystem.IsWindows()) return;
        string root = Path.Combine(Path.GetTempPath(), "rokorag-watch-tests-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(root);
        try
        {
            (InMemoryStorageSourceRepository repository, StorageSource source) =
                await ActiveSourceAsync(root);
            var monitor = new StorageChangeMonitor(repository,
                new StorageSourceManager(repository, new WindowsStorageBindingService(),
                    NullLogger<StorageSourceManager>.Instance));
            using CancellationTokenSource timeout = new(TimeSpan.FromSeconds(10));
            await using IAsyncEnumerator<StorageChange> events =
                monitor.WatchAsync(source.SourceId, timeout.Token).GetAsyncEnumerator(timeout.Token);

            Assert.True(await events.MoveNextAsync());
            Assert.True(events.Current.ReconciliationRequired);
            Assert.Equal("reconcile", events.Current.EventClass);
            Task<bool> next = events.MoveNextAsync().AsTask();
            await Task.Delay(100, timeout.Token);
            await File.WriteAllTextAsync(Path.Combine(root, "hello.txt"), "hello", timeout.Token);

            Assert.True(await next);
            StorageChange observed = events.Current;
            Assert.Equal(source.SourceId, observed.SourceId);
            Assert.Equal("hello.txt", observed.RelativePath);
            Assert.Contains(observed.EventClass, new[] { "create", "update" });
            Assert.False(observed.ReconciliationRequired);
            Assert.NotEqual(Guid.Empty, observed.AgentInstanceId);
            Assert.NotEqual(Guid.Empty, observed.StreamId);
            Assert.True(observed.Sequence > 0);
        }
        finally { Directory.Delete(root, true); }
    }

    // Inactive source cannot be watched.
    [Fact]
    public async Task Inactive_source_cannot_be_watched()
    {
        var repository = new InMemoryStorageSourceRepository(Guid.NewGuid());
        await repository.InitializeAsync(default);
        StorageSource source = await repository.AddAsync(new(
            Guid.NewGuid(), "Files", StorageProviderKind.LocalNtfs,
            StorageLocatorKind.LocalPath, Path.GetTempPath(),
            StorageAuthenticationMode.ServiceContext, null, 1,
            StorageSourceLifecycle.Inactive), 0, default);
        var manager = new StorageSourceManager(repository, new WindowsStorageBindingService(),
            NullLogger<StorageSourceManager>.Instance);
        await using IAsyncEnumerator<StorageChange> events =
            new StorageChangeMonitor(repository, manager).WatchAsync(source.SourceId, default).GetAsyncEnumerator();

        await Assert.ThrowsAsync<StorageSourcePreconditionException>(
            () => events.MoveNextAsync().AsTask());
    }

    private static async Task<(InMemoryStorageSourceRepository Repository, StorageSource Source)>
        ActiveSourceAsync(string root)
    {
        var repository = new InMemoryStorageSourceRepository(Guid.NewGuid());
        await repository.InitializeAsync(default);
        var manager = new StorageSourceManager(repository, new WindowsStorageBindingService(),
            NullLogger<StorageSourceManager>.Instance);
        StorageSource created = await repository.AddAsync(new(
            Guid.NewGuid(), "Files", StorageProviderKind.LocalNtfs,
            StorageLocatorKind.LocalPath, root,
            StorageAuthenticationMode.ServiceContext, null, 1,
            StorageSourceLifecycle.Inactive), 0, default);
        await manager.ActivateAsync(created.SourceId, created.Revision, default);
        for (int attempt = 0; attempt < 100; attempt++)
        {
            StorageSource current = (await manager.FindAsync(created.SourceId, default))!.Source;
            if (current.Lifecycle == StorageSourceLifecycle.Active) return (repository, current);
            await Task.Delay(10);
        }
        throw new TimeoutException("Source activation did not complete.");
    }
}
