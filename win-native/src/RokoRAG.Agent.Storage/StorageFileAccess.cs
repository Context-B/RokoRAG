// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Collections.Concurrent;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32.SafeHandles;

namespace RokoRAG.Agent.Storage;

/// <summary>Read-only, source-scoped access. Handles deny rename/delete while a path is used.</summary>
public sealed partial class StorageFileAccess(IStorageSourceManager manager)
{
    private readonly ConcurrentDictionary<Guid, SemaphoreSlim> gates = new();

    /// <summary>Called only while impersonating a locally approved Windows user.</summary>
    public bool CanReadLocalFile(Guid sourceId, string relative, string expectedHash)
    {
        if (!OperatingSystem.IsWindows() || expectedHash.Length != 64 || !expectedHash.All(Uri.IsHexDigit)) return false;
        StorageSource source = Active(sourceId);
        // Remote shares and stored-credential bindings need separate enterprise authorization.
        if (source.Provider != StorageProviderKind.LocalNtfs || source.LocatorKind != StorageLocatorKind.LocalPath ||
            source.AuthenticationMode != StorageAuthenticationMode.ServiceContext) return false;
        using LockedPath root = LockedPath.Open(source.ConfiguredPath, ".", true);
        using LockedPath file = LockedPath.Open(source.ConfiguredPath, relative, false);
        if (file.IsDirectory || file.Size > 512L * 1024 * 1024) return false;
        // Opening under the user's real logon token enforces Windows access checks.
        // Deny writers and deletion while verifying that indexed content is this file.
        using SafeFileHandle handle = LockedPath.OpenHandle(file.Path, 0x80000000, 1);
        file.Verify(handle);
        using FileStream stream = new(handle, FileAccess.Read);
        string hash = Convert.ToHexString(SHA256.HashData(stream));
        return hash.Equals(expectedHash, StringComparison.OrdinalIgnoreCase) && Active(sourceId).Revision == source.Revision;
    }

    /// <summary>Probe read access without loading content or impersonating a chat identity.</summary>
    public bool CanReadAsService(Guid sourceId, string relative)
    {
        try
        {
            StorageSource source = Active(sourceId);
            using LockedPath file = LockedPath.Open(source.ConfiguredPath, relative, false);
            if (file.IsDirectory) return false;
            // GENERIC_READ requests actual file data rights. Share read/write/delete so an ordinary
            // concurrent reader or writer does not lose access while the diagnostic probes the file.
            using SafeFileHandle handle = LockedPath.OpenHandle(file.Path, 0x80000000, 7);
            file.Verify(handle);
            return Active(sourceId).Revision == source.Revision;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or Win32Exception)
        { return false; }
    }

    public static int CompareScanPaths(string left, string right)
    {
        string[] a = left.Split('/'), b = right.Split('/');
        for (int i = 0; i < Math.Min(a.Length, b.Length); i++)
        {
            int comparison = StringComparer.Ordinal.Compare(a[i], b[i]);
            if (comparison != 0) return comparison;
        }
        return a.Length.CompareTo(b.Length);
    }

    public async IAsyncEnumerable<StorageDirectoryEntry> ScanFilesAsync(
        Guid sourceId, string path, IReadOnlyList<string> excludedRoots, string? resumeAfter,
        [EnumeratorCancellation] CancellationToken cancellationToken,
        IReadOnlyList<string>? includePatterns = null, IReadOnlyList<string>? excludePatterns = null)
    {
        if (!OperatingSystem.IsWindows()) throw new IOException("Windows storage is required.");
        path = Normalize(path);
        if (resumeAfter is not null) resumeAfter = Normalize(resumeAfter);
        var excluded = excludedRoots.Select(Normalize).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var rules = new ScanFileRules(sourceId, path, includePatterns ?? [], excludePatterns ?? []);
        var options = new EnumerationOptions { IgnoreInaccessible = false,
            AttributesToSkip = FileAttributes.ReparsePoint, MatchType = MatchType.Simple,
            MatchCasing = MatchCasing.CaseInsensitive };
        StorageSource source = Active(sourceId);
        // Each directory's names are sorted locally. No source-wide read gate or
        // directory/file handle is retained across a yield or network write.
        var pending = new Stack<string>();
        pending.Push(path);
        while (pending.TryPop(out string? relative))
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (excluded.Contains(relative)) continue;
            if (relative != path && resumeAfter is not null && CompareScanPaths(relative, resumeAfter) < 0
                && !resumeAfter.StartsWith(relative + "/", StringComparison.Ordinal)) continue;
            StorageDirectoryEntry entry;
            string[]? children = null;
            try
            {
                using LockedPath target = LockedPath.Open(source.ConfiguredPath, relative, false);
                entry = new(target.RelativePath, target.IsDirectory, target.Identity,
                    target.ModifiedNs, target.Size);
                if (target.IsDirectory)
                {
                    var directory = new DirectoryInfo(target.Path);
                    var directories = directory.EnumerateDirectories("*", options)
                        .Select(child => Normalize(Path.GetRelativePath(source.ConfiguredPath, child.FullName)))
                        .Where(child => !excluded.Contains(child) && rules.CanVisitDirectory(child));
                    var files = rules.SearchPatterns.SelectMany(pattern => directory.EnumerateFiles(pattern, options))
                        .Select(child => Normalize(Path.GetRelativePath(source.ConfiguredPath, child.FullName)))
                        .Where(rules.IncludesFile);
                    children = directories.Concat(files).Distinct(StringComparer.Ordinal)
                        .OrderBy(child => Path.GetFileName(child), StringComparer.Ordinal).ToArray();
                }
            }
            catch (IOException) when (relative != path)
            {
                // A child can disappear or become inaccessible between directory enumeration
                // and its stable metadata read. Treat it as absent from this completed scan so
                // reconciliation cannot retain content the service account can no longer read.
                continue;
            }
            if (children is not null)
            {
                for (int i = children.Length - 1; i >= 0; i--) pending.Push(children[i]);
            }
            else if (resumeAfter is null || CompareScanPaths(entry.RelativePath, resumeAfter) > 0)
            {
                yield return entry;
                await Task.Yield();
            }
            if (Active(sourceId).Revision != source.Revision)
                throw new IOException("The source configuration changed during the scan.");
        }
    }

    public async IAsyncEnumerable<StorageDirectoryEntry> ListDirectoryAsync(
        Guid sourceId,
        string path,
        [EnumeratorCancellation] CancellationToken cancellationToken)
    {
        if (!OperatingSystem.IsWindows()) throw new IOException("Windows storage is required.");
        SemaphoreSlim gate = gates.GetOrAdd(sourceId, _ => new(1));
        if (!await gate.WaitAsync(TimeSpan.FromSeconds(5), cancellationToken))
            throw new TimeoutException("A source read is still in progress.");
        try
        {
            StorageSource source = Active(sourceId);
            using LockedPath root = LockedPath.Open(source.ConfiguredPath, ".", true);
            using LockedPath target = LockedPath.Open(source.ConfiguredPath, path, true);
            int count = 0;
            foreach (string child in Directory.EnumerateFileSystemEntries(target.Path, "*",
                new EnumerationOptions { IgnoreInaccessible = false, AttributesToSkip = 0 }))
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (++count > 10000)
                    throw new IOException("Directory exceeds the 10000-entry read limit.");
                FileAttributes attributes = File.GetAttributes(child);
                if ((attributes & FileAttributes.ReparsePoint) != 0) continue;
                using LockedPath entry = LockedPath.Open(
                    source.ConfiguredPath,
                    System.IO.Path.GetRelativePath(source.ConfiguredPath, child),
                    false);
                yield return new StorageDirectoryEntry(
                    entry.RelativePath,
                    entry.IsDirectory,
                    entry.Identity,
                    entry.ModifiedNs,
                    entry.Size);
            }
            if (Active(sourceId).Revision != source.Revision)
                throw new IOException("The source changed during the read.");
        }
        finally { gate.Release(); }
    }

    public async Task<object> ExecuteAsync(Guid sourceId, string operation, string path,
        string? expectedGeneration, string? expectedIdentity, CancellationToken cancellationToken)
    {
        if (!OperatingSystem.IsWindows()) throw new IOException("Windows storage is required.");
        SemaphoreSlim gate = gates.GetOrAdd(sourceId, _ => new(1));
        if (!await gate.WaitAsync(TimeSpan.FromSeconds(5), cancellationToken))
            throw new TimeoutException("A source read is still in progress.");
        // Cancellation limits the caller wait, not the underlying synchronous Windows operation.
        // Keep the per-source slot until Windows returns so timeouts cannot accumulate workers.
        Task<object> work = Task.Factory.StartNew(() =>
        {
            try
            {
                StorageSource source = Active(sourceId);
                using LockedPath root = LockedPath.Open(source.ConfiguredPath, ".", true);
                string generation = $"{source.Revision}:{root.Identity}";
                if (expectedGeneration is not null && expectedGeneration != generation)
                    throw new IOException("The source changed. Retry the scan.");
                LockedPath opened;
                try { opened = LockedPath.Open(source.ConfiguredPath, path, operation != "stat"); }
                catch (FileNotFoundException) when (operation == "stat")
                {
                    if (Active(sourceId).Revision != source.Revision) throw new IOException("Source changed.");
                    return new { generation, identity = "", exists = false, confirmedMissing = true };
                }
                using LockedPath target = opened;
                if (expectedIdentity is not null && expectedIdentity != target.Identity)
                    throw new IOException("The file or directory changed. Retry the scan.");
                object result;
                if (operation == "inspect")
                    result = new { generation, identity = target.Identity, relativePath = target.RelativePath };
                else if (operation is "resolve-export" or "probe-export")
                {
                    if (operation == "probe-export") ProbeExport(target.Path);
                    result = new { generation, identity = target.Identity, relativePath = target.RelativePath,
                        windowsPath = target.CanonicalPath, directoryKey = target.DirectoryKey,
                        comparisonPath = target.ComparisonPath() };
                }
                else if (operation is "children" or "folders")
                {
                    var entries = new List<object>();
                    foreach (string child in Directory.EnumerateFileSystemEntries(target.Path, "*",
                        new EnumerationOptions { IgnoreInaccessible = false, AttributesToSkip = 0 }))
                    {
                        if (entries.Count >= 10000) throw new IOException("Directory exceeds the 10000-entry read limit.");
                        // Never traverse junctions/symlinks: their targets may escape or change scope.
                        FileAttributes attributes = File.GetAttributes(child);
                        if ((attributes & FileAttributes.ReparsePoint) != 0) continue;
                        if (operation == "folders")
                        {
                            if ((attributes & FileAttributes.Directory) != 0)
                                entries.Add(new { relativePath = System.IO.Path.GetRelativePath(source.ConfiguredPath, child).Replace('\\', '/'), directory = true });
                            continue;
                        }
                        using LockedPath entry = LockedPath.Open(source.ConfiguredPath,
                            System.IO.Path.GetRelativePath(source.ConfiguredPath, child), false);
                        entries.Add(new { relativePath = entry.RelativePath, directory = entry.IsDirectory,
                            identity = entry.Identity, modifiedNs = entry.ModifiedNs, size = entry.Size });
                    }
                    result = new { generation, identity = target.Identity, entries };
                }
                else if (operation == "stat")
                    result = new { generation, identity = target.Identity, exists = true, directory = target.IsDirectory,
                        relativePath = target.RelativePath, modifiedNs = target.ModifiedNs, size = target.Size,
                        etag = EntityTag(generation, target.Identity) };
                else throw new ArgumentException("Unknown storage read operation.");
                if (Active(sourceId).Revision != source.Revision)
                    throw new IOException("The source changed during the read.");
                return result;
            }
            finally { gate.Release(); }
        }, CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);
        // Observe late failures when the HTTP caller has already timed out.
        _ = work.ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
        return await work.WaitAsync(TimeSpan.FromSeconds(30), cancellationToken);
    }

    public async Task<StorageContent> OpenContentAsync(Guid sourceId, string path, CancellationToken cancellationToken,
        Func<string, CancellationToken, Task>? authorize = null)
    {
        if (!OperatingSystem.IsWindows()) throw new IOException("Windows storage is required.");
        SemaphoreSlim gate = gates.GetOrAdd(sourceId, _ => new(1));
        if (!await gate.WaitAsync(TimeSpan.FromSeconds(5), cancellationToken))
            throw new TimeoutException("A source read is still in progress.");
        Task<StorageContent> work = Task.Factory.StartNew(() =>
        {
            LockedPath? root = null;
            LockedPath? target = null;
            SafeFileHandle? handle = null;
            try
            {
                StorageSource source = Active(sourceId);
                root = LockedPath.Open(source.ConfiguredPath, ".", true);
                string generation = $"{source.Revision}:{root.Identity}";
                target = LockedPath.Open(source.ConfiguredPath, path, false);
                if (target.IsDirectory) throw new IOException("Content requires a file.");
                handle = LockedPath.OpenHandle(target.Path, 0x80000000, 1);
                target.Verify(handle);
                // All path components and the file remain locked through authorization and delivery.
                authorize?.Invoke(target.Path, cancellationToken).GetAwaiter().GetResult();
                cancellationToken.ThrowIfCancellationRequested();
                var stream = new FileStream(handle, FileAccess.Read);
                handle = null;
                var leased = new LeasedReadStream(stream, target, root, gate);
                var result = new StorageContent(leased, generation, target.Identity,
                    target.ModifiedNs, target.Size, EntityTag(generation, target.Identity));
                target = null;
                root = null;
                return result;
            }
            catch
            {
                handle?.Dispose();
                target?.Dispose();
                root?.Dispose();
                gate.Release();
                throw;
            }
        }, CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);
        try { return await work.WaitAsync(TimeSpan.FromSeconds(30), cancellationToken); }
        catch
        {
            _ = work.ContinueWith(task => task.Result.Stream.Dispose(), CancellationToken.None,
                TaskContinuationOptions.OnlyOnRanToCompletion, TaskScheduler.Default);
            throw;
        }
    }

    private static string EntityTag(string generation, string identity) =>
        Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(generation + "\0" + identity))).ToLowerInvariant();

    private StorageSource Active(Guid id)
    {
        if (!manager.IsHydrated)
            throw new IOException("The Native Agent is waiting for its paired root configuration.");
        StorageSource? source = manager.FindAsync(id, CancellationToken.None).AsTask().GetAwaiter().GetResult()?.Source;
        if (source is null || source.Lifecycle != StorageSourceLifecycle.Active)
            throw new IOException("The source must be Active before reading folders or files.");
        return source;
    }

    public static string Normalize(string path)
    {
        string value = path.Replace('\\', '/');
        if (value == ".") return value;
        if (string.IsNullOrWhiteSpace(value) || value.StartsWith('/') || value.Contains(':') ||
            value.Split('/').Any(p => p is "" or "." or ".." || p.EndsWith('.') || p.EndsWith(' ') ||
                p.IndexOfAny(['\0', '*', '?', '"', '<', '>', '|']) >= 0))
            throw new ArgumentException("Use a source-relative path or . for the root.");
        return value;
    }

    private sealed class LockedPath : IDisposable
    {
        private readonly List<SafeFileHandle> handles = [];
        public string Path { get; private set; } = "";
        public string RelativePath { get; private set; } = "";
        public string CanonicalPath { get; private set; } = "";
        // Directory timestamps change when exports are published. Only volume and file ID identify it.
        public string DirectoryKey => info.FileIndexHigh == 0 && info.FileIndexLow == 0
            ? throw new IOException("Windows could not verify the directory identity.")
            : $"{info.VolumeSerialNumber:x8}:{info.FileIndexHigh:x8}{info.FileIndexLow:x8}";
        public string ComparisonPath()
        {
            // A volume GUID unifies local drive letters, including substituted drives.
            // SMB does not supply volume GUID names; retain the resolved UNC namespace.
            if (CanonicalPath.StartsWith(@"\\", StringComparison.Ordinal)) return CanonicalPath;
            return FinalPath(handles[^1], 1);
        }
        private Info info;
        public string Identity => $"{info.VolumeSerialNumber:x8}:{info.FileIndexHigh:x8}{info.FileIndexLow:x8}:{ModifiedNs}:{Size}";
        public bool IsDirectory => (info.FileAttributes & 16) != 0;
        public long Size => ((long)info.FileSizeHigh << 32) | info.FileSizeLow;
        public long ModifiedNs => ((((long)info.LastWriteTimeHigh << 32) | info.LastWriteTimeLow) - 116444736000000000L) * 100;
        public void Verify(SafeFileHandle handle)
        {
            if (!GetFileInformationByHandle(handle, out Info current) ||
                current.FileIndexHigh != info.FileIndexHigh || current.FileIndexLow != info.FileIndexLow ||
                current.VolumeSerialNumber != info.VolumeSerialNumber || current.FileSizeHigh != info.FileSizeHigh ||
                current.FileSizeLow != info.FileSizeLow || current.LastWriteTimeHigh != info.LastWriteTimeHigh ||
                current.LastWriteTimeLow != info.LastWriteTimeLow)
                throw new IOException("File changed while opening content.");
        }
        public static LockedPath Open(string root, string relative, bool directory)
        {
            relative = Normalize(relative);
            var result = new LockedPath();
            try
            {
                string fullRoot = System.IO.Path.GetFullPath(root);
                string current = System.IO.Path.GetPathRoot(fullRoot)!;
                string[] parts = System.IO.Path.GetRelativePath(current, fullRoot).Split(
                    System.IO.Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries);
                foreach (string part in parts.Where(p => p != "."))
                {
                    current = System.IO.Path.Combine(current, part);
                    result.Lock(current);
                }
                if (result.handles.Count == 0) result.Lock(current);
                string canonicalRoot = FinalPath(result.handles[^1]).TrimEnd('\\');
                current = fullRoot;
                if (relative != ".") foreach (string part in relative.Split('/'))
                {
                    current = System.IO.Path.Combine(current, part);
                    result.Lock(current);
                }
                string canonical = FinalPath(result.handles[^1]);
                result.CanonicalPath = canonical.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)
                    ? @"\\" + canonical[8..] : canonical.StartsWith(@"\\?\", StringComparison.Ordinal)
                    ? canonical[4..] : canonical;
                if (!canonical.TrimEnd('\\').Equals(canonicalRoot, StringComparison.OrdinalIgnoreCase) &&
                    !canonical.StartsWith(canonicalRoot + "\\", StringComparison.OrdinalIgnoreCase))
                    throw new IOException("Path resolves outside the source.");
                if (!GetFileInformationByHandle(result.handles[^1], out result.info)) throw new Win32Exception();
                if (directory && !result.IsDirectory) throw new IOException("A directory is required.");
                result.Path = current;
                result.RelativePath = relative == "." ? "." : canonical[(canonicalRoot.Length + 1)..].Replace('\\', '/');
                return result;
            }
            catch { result.Dispose(); throw; }
        }
        private void Lock(string path)
        {
            SafeFileHandle handle = OpenHandle(path, 0, 3);
            handles.Add(handle);
            if (!GetFileInformationByHandle(handle, out Info entry)) throw new Win32Exception();
            if ((entry.FileAttributes & 1024) != 0) throw new IOException("Reparse points are not supported in watched paths.");
        }
        public static string ExtendedPath(string path)
        {
            // P/Invoke does not receive System.IO's automatic extended-path handling.
            // Preserve long local and UNC paths when opening metadata and content handles.
            if (!path.StartsWith(@"\\?\", StringComparison.Ordinal))
            {
                path = System.IO.Path.GetFullPath(path);
                path = path.StartsWith(@"\\", StringComparison.Ordinal)
                    ? @"\\?\UNC\" + path[2..] : @"\\?\" + path;
            }
            return path;
        }
        public static SafeFileHandle OpenHandle(string path, uint access, uint share)
        {
            SafeFileHandle handle = CreateFileW(ExtendedPath(path), access, share, IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
            if (handle.IsInvalid)
            {
                int error = Marshal.GetLastPInvokeError();
                handle.Dispose();
                if (error is 2 or 3) throw new FileNotFoundException("Path not found.");
                throw new IOException("The path is unavailable or access was denied.");
            }
            return handle;
        }
        private static string FinalPath(SafeFileHandle handle, uint volumeFormat = 0)
        {
            var buffer = new StringBuilder(32768);
            uint length = GetFinalPathNameByHandleW(handle, buffer, (uint)buffer.Capacity, volumeFormat);
            if (length == 0 || length >= buffer.Capacity) throw new IOException("Cannot resolve the source identity.");
            return buffer.ToString();
        }
        public void Dispose() { foreach (var handle in handles) handle.Dispose(); }
        [StructLayout(LayoutKind.Sequential)] private struct Info
        {
            public uint FileAttributes, CreationTimeLow, CreationTimeHigh, LastAccessTimeLow, LastAccessTimeHigh,
                LastWriteTimeLow, LastWriteTimeHigh, VolumeSerialNumber, FileSizeHigh, FileSizeLow,
                NumberOfLinks, FileIndexHigh, FileIndexLow;
        }
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateFileW(string path, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle, StringBuilder path, uint size, uint flags);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out Info info);
    }

    private sealed class LeasedReadStream(
        Stream inner, IDisposable target, IDisposable root, SemaphoreSlim gate) : Stream
    {
        private int disposed;
        public override bool CanRead => inner.CanRead;
        public override bool CanSeek => inner.CanSeek;
        public override bool CanWrite => false;
        public override long Length => inner.Length;
        public override long Position { get => inner.Position; set => inner.Position = value; }
        public override void Flush() => inner.Flush();
        public override int Read(byte[] buffer, int offset, int count) => inner.Read(buffer, offset, count);
        public override ValueTask<int> ReadAsync(Memory<byte> buffer, CancellationToken cancellationToken = default) =>
            inner.ReadAsync(buffer, cancellationToken);
        public override long Seek(long offset, SeekOrigin origin) => inner.Seek(offset, origin);
        public override void SetLength(long value) => throw new NotSupportedException();
        public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
        protected override void Dispose(bool disposing)
        {
            if (Interlocked.Exchange(ref disposed, 1) == 0)
            {
                if (disposing) inner.Dispose();
                target.Dispose();
                root.Dispose();
                gate.Release();
            }
            base.Dispose(disposing);
        }
    }
}

public sealed record StorageContent(
    Stream Stream, string Generation, string Identity, long ModifiedNs, long Size, string EntityTag);

public sealed record StorageDirectoryEntry(
    string RelativePath, bool IsDirectory, string Identity, long ModifiedNs, long Size);
