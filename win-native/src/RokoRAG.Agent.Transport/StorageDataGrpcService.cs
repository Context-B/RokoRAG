// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Google.Protobuf.WellKnownTypes;
using Grpc.Core;
using Microsoft.Extensions.Logging;
using RokoRAG.Agent.Storage;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Transport;

public sealed class StorageDataGrpcService(
    StorageChangeMonitor monitor,
    StorageFileAccess files,
    ILogger<StorageDataGrpcService> logger,
    IStorageSourceRepository repository) : StorageData.StorageDataBase
{
    public override async Task ScanFiles(ScanFilesRequest request,
        IServerStreamWriter<ScanFilesResponse> responseStream, ServerCallContext context)
    {
        if (!repository.IsHydrated)
            throw new RpcException(new Status(StatusCode.FailedPrecondition, "Native root configuration is required."));
        if (request.Roots.Count == 0)
            throw new RpcException(new Status(StatusCode.InvalidArgument, "At least one root is required."));
        if (request.ResumeAfter is not null && request.ResumeAfter.RootIndex >= request.Roots.Count)
            throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid resume root."));
        try
        {
            for (int index = 0; index < request.Roots.Count; index++)
            {
                ScanRoot root = request.Roots[index];
                if (!Guid.TryParse(root.Path?.SourceId, out Guid sourceId))
                    throw new ArgumentException("A valid source UUID is required.");
                if (request.ResumeAfter is not null && index < request.ResumeAfter.RootIndex) continue;
                string? after = request.ResumeAfter is not null && index == request.ResumeAfter.RootIndex
                    ? request.ResumeAfter.RelativePath : null;
                await foreach (StorageDirectoryEntry entry in files.ScanFilesAsync(
                    sourceId, root.Path.Value, root.ExcludedRoots, after, context.CancellationToken,
                    root.IncludePatterns, root.ExcludePatterns))
                {
                    long seconds = Math.DivRem(entry.ModifiedNs, 1_000_000_000L, out long nanos);
                    await responseStream.WriteAsync(new ScanFilesResponse {
                        Cursor = new ScanCursor { RootIndex = (uint)index, RelativePath = entry.RelativePath },
                        File = new FileEntry {
                            Path = new RelativePath { SourceId = sourceId.ToString("D"), Value = entry.RelativePath },
                            EntryKind = "file", Size = checked((ulong)Math.Max(0, entry.Size)),
                            ModifiedAt = new Timestamp { Seconds = seconds, Nanos = checked((int)nanos) },
                            FileVersion = entry.Identity
                        }
                    });
                }
            }
            await responseStream.WriteAsync(new ScanFilesResponse { Completed = true });
        }
        catch (ArgumentException error)
        { throw new RpcException(new Status(StatusCode.InvalidArgument, error.Message)); }
        catch (IOException error)
        {
            logger.LogWarning("ScanFiles incomplete error={ErrorType}", error.GetType().Name);
            throw new RpcException(new Status(StatusCode.Unavailable, "Native traversal did not complete."));
        }
    }

    public override async Task ListDirectory(
        ListDirectoryRequest request,
        IServerStreamWriter<FileEntry> responseStream,
        ServerCallContext context)
    {
        if (!Guid.TryParse(request.Path?.SourceId, out Guid sourceId))
            throw new RpcException(new Status(StatusCode.InvalidArgument, "A valid source UUID is required."));
        try
        {
            await foreach (StorageDirectoryEntry entry in files.ListDirectoryAsync(
                sourceId, request.Path.Value, context.CancellationToken))
            {
                long seconds = Math.DivRem(entry.ModifiedNs, 1_000_000_000L, out long nanos);
                await responseStream.WriteAsync(new FileEntry
                {
                    Path = new RelativePath
                    {
                        SourceId = sourceId.ToString("D"),
                        Value = entry.RelativePath
                    },
                    EntryKind = entry.IsDirectory ? "directory" : "file",
                    Size = checked((ulong)Math.Max(0, entry.Size)),
                    ModifiedAt = new Timestamp { Seconds = seconds, Nanos = checked((int)nanos) },
                    FileVersion = entry.Identity
                });
            }
        }
        catch (ArgumentException error)
        {
            throw new RpcException(new Status(StatusCode.InvalidArgument, error.Message));
        }
        catch (FileNotFoundException error)
        {
            throw new RpcException(new Status(StatusCode.NotFound, error.Message));
        }
        catch (IOException error)
        {
            logger.LogWarning("ListDirectory source became unavailable sourceId={SourceId} error={ErrorType}",
                sourceId, error.GetType().Name);
            throw new RpcException(new Status(StatusCode.Unavailable, "The source directory is unavailable."));
        }
    }

    public override async Task WatchFileChanges(
        WatchFileChangesRequest request,
        IServerStreamWriter<SourceEvent> responseStream,
        ServerCallContext context)
    {
        if (!Guid.TryParse(request.SourceId, out Guid sourceId))
            throw new RpcException(new Status(StatusCode.InvalidArgument, "A valid source UUID is required."));

        logger.LogInformation("Docker workload started WatchFileChanges sourceId={SourceId}", sourceId);
        try
        {
            await foreach (StorageChange change in monitor.WatchAsync(sourceId, context.CancellationToken))
            {
                await responseStream.WriteAsync(new SourceEvent
                {
                    AgentInstanceId = change.AgentInstanceId.ToString("D"),
                    StreamId = change.StreamId.ToString("D"),
                    Sequence = change.Sequence,
                    Path = new RelativePath
                    {
                        SourceId = change.SourceId.ToString("D"),
                        Value = change.RelativePath
                    },
                    EventClass = change.EventClass,
                    ReconciliationRequired = change.ReconciliationRequired,
                    ObservedAt = Timestamp.FromDateTimeOffset(change.ObservedAt)
                });
            }
        }
        catch (StorageSourceNotFoundException error)
        {
            throw new RpcException(new Status(StatusCode.NotFound, error.Message));
        }
        catch (StorageSourcePreconditionException error)
        {
            throw new RpcException(new Status(StatusCode.FailedPrecondition, error.Message));
        }
        catch (IOException error)
        {
            logger.LogWarning("WatchFileChanges source became unavailable sourceId={SourceId} error={ErrorType}",
                sourceId, error.GetType().Name);
            throw new RpcException(new Status(StatusCode.Unavailable, "The source change stream is unavailable."));
        }
    }
}
