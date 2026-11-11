// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class RuntimeConfigurationRequestTests
{
    [Fact]
    public async Task ScanWaitsForHydrationBeforeAccessingSources()
    {
        var repository = new InMemoryStorageSourceRepository(Guid.NewGuid());
        var service = new RokoRAG.Agent.Transport.StorageDataGrpcService(null!, null!,
            Microsoft.Extensions.Logging.Abstractions.NullLogger<RokoRAG.Agent.Transport.StorageDataGrpcService>.Instance,
            repository);
        var error = await Assert.ThrowsAsync<Grpc.Core.RpcException>(() =>
            service.ScanFiles(new RokoRAG.Native.V1.ScanFilesRequest(), null!, null!));
        Assert.Equal(Grpc.Core.StatusCode.FailedPrecondition, error.StatusCode);
        Assert.Equal("Native root configuration is required.", error.Status.Detail);
    }

    [Fact]
    public void StartupRequestsAllComponentsAndDuplicatePushesAreHarmless()
    {
        var request = new RuntimeConfigurationRequest();
        Assert.Equal(new[] { "chat", "roots" }, request.Required);
        request.Applied("roots");
        request.Applied("roots");
        Assert.Equal(new[] { "chat" }, request.Required);
        request.Applied("chat");
        Assert.Empty(request.Required);
        var restarted = new RuntimeConfigurationRequest();
        Assert.NotEqual(request.BootId, restarted.BootId);
        Assert.Equal(2, restarted.Required.Length);
    }

    [Fact]
    public void UnknownComponentsCannotAcknowledgeRecovery()
    {
        var request = new RuntimeConfigurationRequest();
        Assert.Throws<ArgumentException>(() => request.Applied("unknown"));
        Assert.Equal(2, request.Required.Length);
    }
}
