// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Threading.Channels;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class StorageProbeLifecycleTests : IDisposable
{
    private readonly string directory = Path.Combine(Path.GetTempPath(), "rokorag-lifecycle-" + Guid.NewGuid());
    private readonly ControlledBinding binding = new();
    private readonly InMemoryStorageSourceRepository repository;
    private readonly StorageSourceManager manager;

    public StorageProbeLifecycleTests()
    {
        repository = new(Guid.NewGuid());
        manager = new(repository, binding, NullLogger<StorageSourceManager>.Instance, TimeSpan.FromMilliseconds(100));
    }

    private async Task<StorageSource> Create() => (await manager.CreateAsync(new("test", StorageProviderKind.Smb,
        StorageLocatorKind.UncPath, @"\\server\share", StorageAuthenticationMode.ServiceContext, null,
        (await repository.GetSnapshotAsync(default)).ConfigurationRevision), default)).Source;
    private async Task<StorageSource> Current(Guid id) => (await manager.FindAsync(id, default))!.Source;

    // Timed out waiters share one probe until actual completion then next probe is
    // fresh.
    [Fact]
    public async Task Timed_out_waiters_share_one_probe_until_actual_completion_then_next_probe_is_fresh()
    {
        StorageSource source = await Create();
        Task<StorageSourceView>[] waiters = Enumerable.Range(0, 12).Select(_ => manager.ProbeAsync(source.SourceId, default).AsTask()).ToArray();
        ControlledCall first = await binding.Next();
        foreach (StorageSourceView view in await Task.WhenAll(waiters)) Assert.Equal("PROBE_TIMED_OUT", view.Status!.ReasonCode);
        Assert.Equal(1, binding.Count);
        Assert.Equal("PROBE_TIMED_OUT", (await manager.ProbeAsync(source.SourceId, default)).Status!.ReasonCode);
        Assert.Equal(1, binding.Count);
        Task<StorageSourceView> survivor = manager.ProbeAsync(source.SourceId, default).AsTask();
        first.Complete();
        Assert.Equal(StorageHealth.Healthy, (await survivor).Status!.Health);
        Task<StorageSourceView> fresh = manager.ProbeAsync(source.SourceId, default).AsTask();
        (await binding.Next()).Complete();
        Assert.Equal(StorageHealth.Healthy, (await fresh).Status!.Health);
        Assert.Equal(2, binding.Count);
        Assert.Equal(StorageSourceLifecycle.Inactive, (await Current(source.SourceId)).Lifecycle);
    }

    // Cancellation does not cancel shared work and different sources are
    // independent.
    [Fact]
    public async Task Cancellation_does_not_cancel_shared_work_and_different_sources_are_independent()
    {
        StorageSource first = await Create(), second = await Create();
        using CancellationTokenSource canceled = new();
        Task<StorageSourceView> abandoned = manager.ProbeAsync(first.SourceId, canceled.Token).AsTask();
        ControlledCall blocked = await binding.Next();
        canceled.Cancel();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => abandoned);
        Task<StorageSourceView> other = manager.ProbeAsync(second.SourceId, default).AsTask();
        (await binding.Next()).Complete();
        Assert.Equal(StorageHealth.Healthy, (await other).Status!.Health);
        Task<StorageSourceView> joined = manager.ProbeAsync(first.SourceId, default).AsTask();
        blocked.Complete();
        Assert.Equal(StorageHealth.Healthy, (await joined).Status!.Health);
        Assert.Equal(2, binding.Count);
    }

    // Failure then retry passes through pending and never claims active before
    // success.
    [Fact]
    public async Task Failure_then_retry_passes_through_pending_and_never_claims_active_before_success()
    {
        StorageSource source = await Create();
        Task<StorageSourceView> attempt = manager.ActivateAsync(source.SourceId, source.Revision, default).AsTask();
        ControlledCall call = await binding.Next();
        Assert.Equal(StorageSourceLifecycle.Pending, (await Current(source.SourceId)).Lifecycle);
        call.Complete(false);
        StorageSourceView failed = await attempt;
        Assert.Equal(StorageSourceLifecycle.Failed, failed.Source.Lifecycle);
        Assert.Equal("ACCESS_DENIED", failed.Source.ActivationReasonCode);
        Task<StorageSourceView> retry = manager.ActivateAsync(source.SourceId, failed.Source.Revision, default).AsTask();
        call = await binding.Next();
        Assert.Equal(StorageSourceLifecycle.Pending, (await Current(source.SourceId)).Lifecycle);
        call.Complete();
        Assert.Equal(StorageSourceLifecycle.Active, (await retry).Source.Lifecycle);
        Assert.Null((await manager.FindAsync(source.SourceId, default))!.Status);
        Assert.All(await manager.ListAsync(false, default), view => Assert.Null(view.Status));
        Assert.Equal(2, binding.Count);
    }

    // Caller timeout leaves pending and late success completes activation.
    [Fact]
    public async Task Caller_timeout_leaves_pending_and_late_success_completes_activation()
    {
        StorageSource source = await Create();
        Task<StorageSourceView> attempt = manager.ActivateAsync(source.SourceId, source.Revision, default).AsTask();
        ControlledCall call = await binding.Next();
        StorageSourceView timedOut = await attempt;
        Assert.Equal(StorageSourceLifecycle.Pending, timedOut.Source.Lifecycle);
        Assert.Equal("PROBE_TIMED_OUT", timedOut.Status!.ReasonCode);
        Task<StorageSourceView> joined = manager.ActivateAsync(source.SourceId, timedOut.Source.Revision, default).AsTask();
        call.Complete();
        Assert.Equal(StorageSourceLifecycle.Active, (await joined).Source.Lifecycle);
        Assert.Equal(1, binding.Count);
    }

    // Deactivation or removal wins over late success.
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task Deactivation_or_removal_wins_over_late_success(bool remove)
    {
        StorageSource source = await Create();
        Task<StorageSourceView> attempt = manager.ActivateAsync(source.SourceId, source.Revision, default).AsTask();
        ControlledCall call = await binding.Next();
        StorageSource pending = await Current(source.SourceId);
        if (remove) await manager.RemoveAsync(source.SourceId, pending.Revision, default);
        else
        {
            StorageSourceView inactive = await manager.DeactivateAsync(source.SourceId, pending.Revision, default);
            await Assert.ThrowsAsync<StorageSourcePreconditionException>(() => manager.ActivateAsync(source.SourceId, inactive.Source.Revision, default).AsTask());
        }
        call.Complete();
        StorageSourceView result = await attempt;
        Assert.Equal(remove ? StorageSourceLifecycle.Removed : StorageSourceLifecycle.Inactive, result.Source.Lifecycle);
        Assert.Equal("ACTIVATION_SUPERSEDED", result.Status!.ReasonCode);
    }

    // Fresh agent is empty until controller snapshot rehydrates same source ID.
    [Fact]
    public async Task Fresh_agent_is_empty_until_controller_snapshot_rehydrates_same_source_id()
    {
        Guid sourceId = Guid.NewGuid();
        InMemoryStorageSourceRepository restarted = new(Guid.NewGuid());
        StorageSourceManager restartedManager = new(restarted, binding, NullLogger<StorageSourceManager>.Instance);
        Assert.Empty(await restartedManager.ListAsync(false, default));

        IReadOnlyList<StorageSourceView> applied = await restartedManager.ApplyConfigurationAsync(4,
            [new(sourceId, "test", StorageProviderKind.Smb, StorageLocatorKind.UncPath,
                @"\\server\share", StorageAuthenticationMode.ServiceContext, null, 9, false)], default);

        Assert.True(restarted.IsHydrated);
        Assert.Equal(sourceId, Assert.Single(applied).Source.SourceId);
        Assert.Equal(StorageSourceLifecycle.Inactive, Assert.Single(applied).Source.Lifecycle);
        Assert.Equal(0, binding.Count);
    }

    // Lost access marks active source failed until a new desired revision
    // reconnects.
    [Fact]
    public async Task Lost_access_marks_active_source_failed_until_a_new_desired_revision_reconnects()
    {
        StorageSource source = await Create();
        await repository.ReplaceAsync(source with { Lifecycle = StorageSourceLifecycle.Active }, source.Revision, default);
        await manager.MarkDisconnectedAsync(source.SourceId, "SOURCE_ACCESS_LOST");
        StorageSource disconnected = await Current(source.SourceId);
        Assert.Equal(StorageSourceLifecycle.Failed, disconnected.Lifecycle);
        Assert.Equal("SOURCE_ACCESS_LOST", disconnected.ActivationReasonCode);

        await manager.ApplyConfigurationAsync(3,
            [new(source.SourceId, source.DisplayName, source.Provider, source.LocatorKind,
                source.ConfiguredPath, source.AuthenticationMode, null, disconnected.Revision + 1, true)], default);
        ControlledCall reconnect = await binding.Next();
        Assert.Equal(StorageSourceLifecycle.Pending, (await Current(source.SourceId)).Lifecycle);
        reconnect.Complete();
    }

    // Replaying a revision requires the same desired configuration.
    [Fact]
    public async Task Replaying_a_revision_requires_the_same_desired_configuration()
    {
        Guid sourceId = Guid.NewGuid();
        DesiredStorageSource desired = new(sourceId, "test", StorageProviderKind.Smb,
            StorageLocatorKind.UncPath, @"\\server\share", StorageAuthenticationMode.ServiceContext,
            null, 2, false);
        await manager.ApplyConfigurationAsync(7, [desired], default);

        await manager.ApplyConfigurationAsync(7, [desired], default);
        await Assert.ThrowsAsync<StorageSourceConflictException>(() => manager.ApplyConfigurationAsync(
            7, [desired with { DisplayName = "changed without a revision" }], default).AsTask());
    }

    // Controller deactivation releases the active binding.
    [Fact]
    public async Task Controller_deactivation_releases_the_active_binding()
    {
        Guid sourceId = Guid.NewGuid();
        DesiredStorageSource active = new(sourceId, "test", StorageProviderKind.Smb,
            StorageLocatorKind.UncPath, @"\\server\share", StorageAuthenticationMode.ServiceContext,
            null, 2, true);
        await manager.ApplyConfigurationAsync(7, [active], default);
        (await binding.Next()).Complete();
        await WaitUntil(() => Current(sourceId).ContinueWith(task =>
            task.Result.Lifecycle == StorageSourceLifecycle.Active));

        await manager.ApplyConfigurationAsync(8, [active with { Revision = 3, DesiredActive = false }], default);

        Assert.Equal(StorageSourceLifecycle.Inactive, (await Current(sourceId)).Lifecycle);
        Assert.Equal(1, binding.ReleaseCount);
    }

    private static async Task WaitUntil(Func<Task<bool>> condition)
    {
        using CancellationTokenSource timeout = new(TimeSpan.FromSeconds(5));
        while (!await condition()) await Task.Delay(10, timeout.Token);
    }

    public void Dispose() { if (Directory.Exists(directory)) Directory.Delete(directory, true); }

    private sealed record ControlledCall(TaskCompletionSource<StorageSourceStatus> Completion)
    {
        public void Complete(bool success = true) => Completion.SetResult(new(success ? StorageHealth.Healthy : StorageHealth.Unavailable,
            success ? "DIRECTORY_ENUMERATION_SUCCEEDED" : "ACCESS_DENIED", null, null, DateTimeOffset.UtcNow));
    }
    private sealed class ControlledBinding : IStorageBindingService
    {
        private readonly Channel<ControlledCall> calls = Channel.CreateUnbounded<ControlledCall>();
        private int count;
        private int releases;
        public int Count => Volatile.Read(ref count);
        public int ReleaseCount => Volatile.Read(ref releases);
        public Task<ControlledCall> Next() => calls.Reader.ReadAsync().AsTask().WaitAsync(TimeSpan.FromSeconds(5));
        public ValueTask<StorageSourceStatus> ProbeAsync(StorageSource source, CancellationToken cancellationToken)
        {
            Interlocked.Increment(ref count);
            TaskCompletionSource<StorageSourceStatus> completion = new(TaskCreationOptions.RunContinuationsAsynchronously);
            calls.Writer.TryWrite(new(completion));
            return new(completion.Task);
        }
        public ValueTask ReleaseAsync(StorageSource source, CancellationToken cancellationToken)
        {
            Interlocked.Increment(ref releases);
            return ValueTask.CompletedTask;
        }
    }
}
