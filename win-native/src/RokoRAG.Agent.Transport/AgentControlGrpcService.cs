// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Grpc.Core;
using Microsoft.Extensions.Logging;
using RokoRAG.Agent.Storage;
using RokoRAG.Native.V1;
using Timestamp = Google.Protobuf.WellKnownTypes.Timestamp;

namespace RokoRAG.Agent.Transport;

public sealed class AgentControlGrpcService(
    IStorageSourceRepository repository,
    IStorageSourceCatalog sourceCatalog,
    ILogger<AgentControlGrpcService> logger) : AgentControl.AgentControlBase
{
    public override async Task<AgentInfo> GetAgentInfo(
        Empty request,
        ServerCallContext context)
    {
        logger.LogInformation("Docker workload call GetAgentInfo");
        StorageSourceSnapshot snapshot = await repository.GetSnapshotAsync(
            context.CancellationToken);
        AgentInfo response = new()
        {
            AgentInstanceId = snapshot.AgentInstanceId.ToString("D"),
            HostPlatform = "windows",
            ContractVersion = AgentRuntimeIdentity.ContractVersion,
            ServerTime = Timestamp.FromDateTimeOffset(DateTimeOffset.UtcNow)
        };
        response.Capabilities.AddRange(AgentRuntimeIdentity.Capabilities);
        return response;
    }

    public override async Task<ListSourcesResponse> ListSources(
        ListSourcesRequest request,
        ServerCallContext context)
    {
        logger.LogInformation(
            "Docker workload call ListSources includeRemoved={IncludeRemoved}",
            request.IncludeRemoved);
        IReadOnlyList<StorageSourceView> sources = await sourceCatalog.ListAsync(
            request.IncludeRemoved,
            context.CancellationToken);

        ListSourcesResponse response = new();
        response.Sources.AddRange(sources.Select(ToContract));
        return response;
    }

    private static SourceDescriptor ToContract(StorageSourceView view) => new()
    {
        SourceId = view.Source.SourceId.ToString("D"),
        DisplayName = view.Source.DisplayName,
        Kind = view.Source.Provider switch
        {
            StorageProviderKind.Smb => SourceKind.Smb,
            StorageProviderKind.LocalNtfs => SourceKind.Local,
            _ => SourceKind.Unspecified
        },
        State = view.Source.Lifecycle switch
        {
            StorageSourceLifecycle.Removed => SourceState.Removed,
            StorageSourceLifecycle.Failed => SourceState.Error,
            StorageSourceLifecycle.Active when view.Status is null => SourceState.Healthy,
            _ => view.Status?.Health switch
            {
                StorageHealth.Healthy => SourceState.Healthy,
                StorageHealth.Error => SourceState.Error,
                _ => SourceState.Unavailable
            }
        },
        HealthReason = view.Status?.ReasonCode ?? view.Source.ActivationReasonCode ?? "ACCESS_NOT_PROBED",
        ConfigurationRevision = view.Source.Revision,
        MountGeneration = view.Status?.BindingGeneration ?? string.Empty,
        CaseSensitive = false,
        ObservedAt = view.Status is null ? null : Timestamp.FromDateTimeOffset(view.Status.ObservedAt)
    };
}
