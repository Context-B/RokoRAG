// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Runtime.CompilerServices;
using System.Threading.Channels;

namespace RokoRAG.Agent.Storage;

public sealed record StorageChange(
    Guid AgentInstanceId,
    Guid StreamId,
    ulong Sequence,
    Guid SourceId,
    string RelativePath,
    string EventClass,
    bool ReconciliationRequired,
    DateTimeOffset ObservedAt);

/// <summary>
/// Converts Windows filesystem notifications into a bounded, source-scoped
/// stream. Notifications never enumerate descendants; uncertain directory and
/// overflow events explicitly request indexer-owned reconciliation.
/// </summary>
public sealed class StorageChangeMonitor(
    IStorageSourceRepository repository,
    IStorageSourceCatalog catalog)
{
    private const int BufferCapacity = 4096;
    private readonly Guid streamId = Guid.NewGuid();
    private long sequence = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() * 1_000;

    public async IAsyncEnumerable<StorageChange> WatchAsync(
        Guid sourceId,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        StorageSourceView? view = await catalog.FindAsync(sourceId, cancellationToken);
        if (view is null) throw new StorageSourceNotFoundException(sourceId);
        if (view.Source.Lifecycle != StorageSourceLifecycle.Active)
            throw new StorageSourcePreconditionException("The source must be Active before watching changes.");

        StorageSourceSnapshot snapshot = await repository.GetSnapshotAsync(cancellationToken);
        Channel<StorageChange> changes = Channel.CreateBounded<StorageChange>(
            new BoundedChannelOptions(BufferCapacity)
            {
                SingleReader = true,
                SingleWriter = false,
                FullMode = BoundedChannelFullMode.Wait
            });
        int reconciliationPending = 0;

        void Publish(string fullPath, string eventClass, bool reconcile)
        {
            string relative;
            try { relative = NormalizeRelative(view.Source.ConfiguredPath, fullPath); }
            catch (ArgumentException)
            {
                Interlocked.Exchange(ref reconciliationPending, 1);
                return;
            }
            StorageChange change = new(
                snapshot.AgentInstanceId,
                streamId,
                unchecked((ulong)Interlocked.Increment(ref sequence)),
                sourceId,
                relative,
                eventClass,
                reconcile,
                DateTimeOffset.UtcNow);
            if (!changes.Writer.TryWrite(change))
                Interlocked.Exchange(ref reconciliationPending, 1);
        }

        using FileSystemWatcher watcher = new(view.Source.ConfiguredPath)
        {
            IncludeSubdirectories = true,
            InternalBufferSize = 64 * 1024,
            NotifyFilter = NotifyFilters.FileName | NotifyFilters.DirectoryName |
                           NotifyFilters.LastWrite | NotifyFilters.Size |
                           NotifyFilters.CreationTime
        };
        watcher.Created += (_, eventArgs) =>
        {
            bool directory = Directory.Exists(eventArgs.FullPath);
            Publish(eventArgs.FullPath, directory ? "reconcile" : "create", directory);
        };
        watcher.Changed += (_, eventArgs) =>
        {
            bool directory = Directory.Exists(eventArgs.FullPath);
            Publish(eventArgs.FullPath, directory ? "reconcile" : "update", directory);
        };
        watcher.Deleted += (_, eventArgs) =>
            Publish(eventArgs.FullPath, "delete", true);
        watcher.Renamed += (_, eventArgs) =>
        {
            if (Directory.Exists(eventArgs.FullPath))
            {
                Publish(eventArgs.FullPath, "reconcile", true);
                return;
            }
            Publish(eventArgs.OldFullPath, "delete", false);
            Publish(eventArgs.FullPath, "create", false);
        };
        watcher.Error += (_, _) => Publish(view.Source.ConfiguredPath, "reconcile", true);
        watcher.EnableRaisingEvents = true;

        // Establish a complete-inventory boundary for the gap before this
        // ephemeral watcher became active. Later notifications remain buffered
        // while the indexer performs that reconciliation.
        yield return new(
            snapshot.AgentInstanceId,
            streamId,
            unchecked((ulong)Interlocked.Increment(ref sequence)),
            sourceId,
            ".",
            "reconcile",
            true,
            DateTimeOffset.UtcNow);

        while (!cancellationToken.IsCancellationRequested)
        {
            if (Interlocked.Exchange(ref reconciliationPending, 0) != 0)
                yield return new(
                    snapshot.AgentInstanceId,
                    streamId,
                    unchecked((ulong)Interlocked.Increment(ref sequence)),
                    sourceId,
                    ".",
                    "reconcile",
                    true,
                    DateTimeOffset.UtcNow);

            if (!await changes.Reader.WaitToReadAsync(cancellationToken)) yield break;
            while (changes.Reader.TryRead(out StorageChange? change)) yield return change;
        }
    }

    private static string NormalizeRelative(string root, string fullPath)
    {
        string relative = Path.GetRelativePath(Path.GetFullPath(root), Path.GetFullPath(fullPath));
        if (relative == ".") return relative;
        if (Path.IsPathRooted(relative) || relative == ".." ||
            relative.StartsWith(".." + Path.DirectorySeparatorChar, StringComparison.Ordinal))
            throw new ArgumentException("The observed path is outside the source root.");
        return relative.Replace('\\', '/');
    }
}
