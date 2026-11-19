// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class StorageSourceTests : IDisposable
{
    private readonly string _directory = Path.Combine(
        Path.GetTempPath(),
        "rokorag-win-agent-tests",
        Guid.NewGuid().ToString("N"));

    // Repository applies versioned controller snapshot without writing state.
    [Fact]
    public async Task RepositoryAppliesVersionedControllerSnapshotWithoutWritingState()
    {
        InMemoryStorageSourceRepository repository = CreateRepository();
        await repository.InitializeAsync(CancellationToken.None);
        StorageSource source = CreateSmbSource();
        StorageSourceSnapshot applied = await repository.ApplyConfigurationAsync(
            7, [source], CancellationToken.None);

        Assert.True(repository.IsHydrated);
        Assert.Equal<ulong>(7, applied.ConfigurationRevision);
        StorageSource stored = Assert.Single(applied.Sources);
        Assert.Equal(source.SourceId, stored.SourceId);
        Assert.Equal(@"\\server\share", stored.ConfiguredPath);
        Assert.False(File.Exists(Path.Combine(_directory, "agent-state.json")));
    }

    // Repository rejects stale configuration revision.
    [Fact]
    public async Task RepositoryRejectsStaleConfigurationRevision()
    {
        InMemoryStorageSourceRepository repository = CreateRepository();
        await repository.InitializeAsync(CancellationToken.None);

        await Assert.ThrowsAsync<StorageSourceConflictException>(() =>
            repository.AddAsync(
                CreateSmbSource(),
                expectedConfigurationRevision: 9,
                CancellationToken.None).AsTask());
    }

    // Legacy JSON is available for one import and removed only after hydration.
    [Fact]
    public async Task LegacyJsonIsAvailableForOneImportAndRemovedOnlyAfterHydration()
    {
        Directory.CreateDirectory(_directory);
        string statePath = Path.Combine(_directory, "agent-state.json");
        Guid sourceId = Guid.NewGuid();
        await File.WriteAllTextAsync(statePath, $$"""
            {
              "schemaVersion": 2,
              "agentInstanceId": "{{Guid.NewGuid()}}",
              "configurationRevision": 9,
              "sources": [{
                "sourceId": "{{sourceId}}",
                "displayName": "Research share",
                "provider": "smb",
                "locatorKind": "uncPath",
                "configuredPath": "\\\\server\\share",
                "authenticationMode": "serviceContext",
                "credentialId": null,
                "revision": 4,
                "lifecycle": "active",
                "activationReasonCode": null
              }]
            }
            """);
        IReadOnlyList<StorageSource> migrated = LegacyStorageSourceMigration.Read(statePath);
        InMemoryStorageSourceRepository repository = new(Guid.NewGuid(), migrated,
            () => File.Delete(statePath));
        await repository.InitializeAsync(default);

        Assert.True(File.Exists(statePath));
        Assert.Equal(sourceId, Assert.Single((await repository.GetSnapshotAsync(default)).Sources).SourceId);
        await repository.ApplyConfigurationAsync(10, migrated, default);
        Assert.False(File.Exists(statePath));
    }

    // Manager runs lifecycle through binding boundary.
    [Fact]
    public async Task ManagerRunsLifecycleThroughBindingBoundary()
    {
        InMemoryStorageSourceRepository repository = CreateRepository();
        await repository.InitializeAsync(CancellationToken.None);
        RecordingBindingService binding = new();
        StorageSourceManager manager = new(
            repository,
            binding,
            NullLogger<StorageSourceManager>.Instance);

        StorageSourceView created = await manager.CreateAsync(new CreateStorageSource(
            "Research share",
            StorageProviderKind.Smb,
            StorageLocatorKind.UncPath,
            @"\\server\share",
            StorageAuthenticationMode.ServiceContext,
            null,
            ExpectedConfigurationRevision: 0), CancellationToken.None);
        StorageSourceView activated = await manager.ActivateAsync(
            created.Source.SourceId,
            created.Source.Revision,
            CancellationToken.None);
        StorageSourceView probed = await manager.ProbeAsync(
            created.Source.SourceId,
            CancellationToken.None);
        StorageSourceView deactivated = await manager.DeactivateAsync(
            created.Source.SourceId,
            activated.Source.Revision,
            CancellationToken.None);
        StorageSource removed = await manager.RemoveAsync(
            created.Source.SourceId,
            deactivated.Source.Revision,
            CancellationToken.None);

        Assert.Equal(StorageSourceLifecycle.Active, activated.Source.Lifecycle);
        Assert.Equal("TEST_BINDING", probed.Status!.ReasonCode);
        Assert.Equal(StorageSourceLifecycle.Removed, removed.Lifecycle);
        Assert.Empty(removed.ConfiguredPath);
        Assert.Equal(["Probe", "Probe"], binding.Operations);
        Assert.Equal(2, binding.ReleaseCount);
        Assert.Empty(await manager.ListAsync(
            includeRemoved: false,
            CancellationToken.None));
    }

    // Validation allows mapped drive for smb.
    [Fact]
    public void ValidationAllowsMappedDriveForSmb()
    {
        StorageSource normalized = StorageSourceValidation.NormalizeAndValidate(
            CreateSmbSource() with
            {
                LocatorKind = StorageLocatorKind.MappedDrive,
                ConfiguredPath = @"Z:\Research"
            });

        Assert.Equal(@"Z:\Research", normalized.ConfiguredPath);
    }

    public void Dispose()
    {
        string fullPath = Path.GetFullPath(_directory);
        string testRoot = Path.GetFullPath(Path.Combine(
            Path.GetTempPath(),
            "rokorag-win-agent-tests")) + Path.DirectorySeparatorChar;
        if (Directory.Exists(fullPath) && fullPath.StartsWith(testRoot, StringComparison.OrdinalIgnoreCase))
        {
            Directory.Delete(fullPath, recursive: true);
        }
    }

    private static InMemoryStorageSourceRepository CreateRepository() => new(Guid.NewGuid());

    private static StorageSource CreateSmbSource() => new(
        Guid.NewGuid(),
        "Research share",
        StorageProviderKind.Smb,
        StorageLocatorKind.UncPath,
        @"\\server\share",
        StorageAuthenticationMode.ServiceContext,
        null,
        Revision: 1,
        StorageSourceLifecycle.Inactive);

    private sealed class RecordingBindingService : IStorageBindingService
    {
        public List<string> Operations { get; } = [];

        public int ReleaseCount { get; private set; }

        public ValueTask<StorageSourceStatus> ProbeAsync(
            StorageSource source,
            CancellationToken cancellationToken)
        {
            Operations.Add("Probe");
            return ValueTask.FromResult(new StorageSourceStatus(
                StorageHealth.Healthy,
                "TEST_BINDING",
                null,
                null,
                DateTimeOffset.UtcNow));
        }

        public ValueTask ReleaseAsync(
            StorageSource source,
            CancellationToken cancellationToken)
        {
            ReleaseCount++;
            return ValueTask.CompletedTask;
        }
    }
}
