// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Text.Json;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class StorageFileAccessTests
{
    // Exercise actual Windows sharing, probe cleanup, checksum failure and recovery after a lost acknowledgement.
    [Fact]
    public async Task BackupDeliveryPublishesOnlyOneVerifiedPackage()
    {
        if (!OperatingSystem.IsWindows()) return;
        var root = Directory.CreateTempSubdirectory("rokorag-export-");
        try
        {
            Directory.CreateDirectory(Path.Combine(root.FullName, "Docs"));
            var backups = Directory.CreateDirectory(Path.Combine(root.FullName, "Backups"));
            var repository = new InMemoryStorageSourceRepository(Guid.NewGuid());
            await repository.InitializeAsync(default);
            var manager = new StorageSourceManager(repository, new WindowsStorageBindingService(), NullLogger<StorageSourceManager>.Instance);
            var source = (await manager.CreateAsync(new CreateStorageSource("Data", StorageProviderKind.LocalNtfs,
                StorageLocatorKind.LocalPath, root.FullName, StorageAuthenticationMode.ServiceContext, null, 0), default)).Source;
            await manager.ActivateAsync(source.SourceId, source.Revision, default);
            var access = new StorageFileAccess(manager);
            for (int retry = 0; retry < 100 && (await manager.FindAsync(source.SourceId, default))!.Source.Lifecycle != StorageSourceLifecycle.Active; retry++)
                await Task.Delay(10);
            var probe = JsonSerializer.SerializeToElement(await access.ExecuteAsync(source.SourceId, "probe-export", "Backups", null, null, default));
            Assert.Equal(backups.FullName, probe.GetProperty("windowsPath").GetString(), ignoreCase: true);
            Assert.Empty(backups.EnumerateFileSystemInfos());
            // Listing still succeeds when the Windows identity lacks file creation rights.
            var original = backups.GetAccessControl();
            var restricted = backups.GetAccessControl();
            using var user = System.Security.Principal.WindowsIdentity.GetCurrent();
            restricted.AddAccessRule(new System.Security.AccessControl.FileSystemAccessRule(user.User!,
                System.Security.AccessControl.FileSystemRights.CreateFiles, System.Security.AccessControl.AccessControlType.Deny));
            try
            {
                backups.SetAccessControl(restricted);
                await access.ExecuteAsync(source.SourceId, "folders", "Backups", null, null, default);
                await Assert.ThrowsAsync<UnauthorizedAccessException>(() =>
                    access.ExecuteAsync(source.SourceId, "probe-export", "Backups", null, null, default));
            }
            finally
            {
                restricted.SetSecurityDescriptorBinaryForm(original.GetSecurityDescriptorBinaryForm(),
                    System.Security.AccessControl.AccessControlSections.Access);
                backups.SetAccessControl(restricted);
            }
            string key = probe.GetProperty("directoryKey").GetString()!;
            var alias = (await manager.CreateAsync(new CreateStorageSource("Backup alias", StorageProviderKind.LocalNtfs,
                StorageLocatorKind.LocalPath, backups.FullName, StorageAuthenticationMode.ServiceContext, null,
                (await repository.GetSnapshotAsync(default)).ConfigurationRevision), default)).Source;
            await manager.ActivateAsync(alias.SourceId, alias.Revision, default);
            for (int retry = 0; retry < 100 && (await manager.FindAsync(alias.SourceId, default))!.Source.Lifecycle != StorageSourceLifecycle.Active; retry++)
                await Task.Delay(10);
            var viaAlias = JsonSerializer.SerializeToElement(await access.ExecuteAsync(alias.SourceId, "resolve-export", ".", null, null, default));
            Assert.Equal(key, viaAlias.GetProperty("directoryKey").GetString());
            Assert.Equal(probe.GetProperty("comparisonPath").GetString(), viaAlias.GetProperty("comparisonPath").GetString());
            string name = $"backup-{Guid.NewGuid():D}-20260102T120000Z-{Guid.NewGuid():N}.tar.age";
            byte[] bytes = System.Security.Cryptography.RandomNumberGenerator.GetBytes(512);
            string hash = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(bytes));
            Task<bool> Deliver(byte[] content, ExportRetention? policy = null) =>
                access.PublishExportAsync(source.SourceId, "Backups", key, name, bytes.Length, hash, new MemoryStream(content), default, policy);
            // An impossible reserve models a full destination without consuming the test host's disk.
            await Assert.ThrowsAsync<IOException>(() => Deliver(bytes, new("manual", 1, double.MaxValue, 1, false)));
            await Assert.ThrowsAsync<IOException>(() => Deliver(bytes[..128]));
            Assert.Empty(backups.EnumerateFileSystemInfos());
            Assert.True(await Deliver(bytes));
            Assert.True(await Deliver(bytes));
            Assert.Equal(bytes, File.ReadAllBytes(Assert.Single(backups.GetFiles()).FullName));
            File.WriteAllText(Path.Combine(root.FullName, "Docs", "indexed.txt"), "indexed");
            var scanned = new List<string>();
            await foreach (var entry in access.ScanFilesAsync(source.SourceId, "Docs", [], null, default))
                scanned.Add(entry.RelativePath);
            Assert.Equal(["Docs/indexed.txt"], scanned);
        }
        finally { root.Delete(recursive: true); }
    }
    // Rejects ambiguous and escaping paths.
    [Theory]
    [InlineData("../outside")]
    [InlineData("C:\\outside")]
    [InlineData("folder/../outside")]
    [InlineData("folder/file:stream")]
    [InlineData("/absolute")]
    [InlineData("folder.")]
    [InlineData("")]
    public void RejectsAmbiguousAndEscapingPaths(string path) =>
        Assert.Throws<ArgumentException>(() => StorageFileAccess.Normalize(path));

    // Reads root and content and rejects stale or inactive source.
    [Fact]
    public async Task ReadsRootAndContentAndRejectsStaleOrInactiveSource()
    {
        if (!OperatingSystem.IsWindows()) return;
        string directory = Path.Combine(Path.GetTempPath(), "rokorag-file-tests-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        try
        {
            string sourceRoot = Path.Combine(directory, "files");
            Directory.CreateDirectory(sourceRoot);
            File.WriteAllText(Path.Combine(sourceRoot, "hello.txt"), "hello");
            Directory.CreateDirectory(Path.Combine(sourceRoot, "nested"));
            string longFolder = new('d', 180);
            string longFile = new string('f', 120) + ".txt";
            Directory.CreateDirectory(Path.Combine(sourceRoot, longFolder));
            string longPath = Path.Combine(sourceRoot, longFolder, longFile);
            Assert.True(longPath.Length > 260);
            File.WriteAllText(longPath, "long path content");
            var repository = new InMemoryStorageSourceRepository(Guid.NewGuid());
            await repository.InitializeAsync(default);
            var manager = new StorageSourceManager(repository, new WindowsStorageBindingService(), NullLogger<StorageSourceManager>.Instance);
            var created = await manager.CreateAsync(new CreateStorageSource("Files", StorageProviderKind.LocalNtfs,
                StorageLocatorKind.LocalPath, sourceRoot, StorageAuthenticationMode.ServiceContext, null, 0), default);
            var access = new StorageFileAccess(manager);
            await Assert.ThrowsAsync<IOException>(() => access.ExecuteAsync(created.Source.SourceId, "inspect", ".", null, null, default));
            await manager.ActivateAsync(created.Source.SourceId, created.Source.Revision, default);
            StorageSource active = created.Source;
            for (int i = 0; i < 100; i++)
            {
                active = (await manager.FindAsync(created.Source.SourceId, default))!.Source;
                if (active.Lifecycle == StorageSourceLifecycle.Active) break;
                await Task.Delay(10);
            }
            Assert.Equal(StorageSourceLifecycle.Active, active.Lifecycle);
            await Assert.ThrowsAsync<UnauthorizedAccessException>(() => access.OpenContentAsync(active.SourceId, "hello.txt", default,
                (_, _) => throw new UnauthorizedAccessException()));
            var authorized = await access.OpenContentAsync(active.SourceId, "hello.txt", default, (path, _) => {
                Assert.Equal(Path.Combine(sourceRoot, "hello.txt"), path);
                Assert.Throws<IOException>(() => File.Move(path, path + ".moved"));
                return Task.CompletedTask;
            });
            await authorized.Stream.DisposeAsync();
            string hash = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Encoding.UTF8.GetBytes("hello")));
            Assert.True(access.CanReadAsService(active.SourceId, "hello.txt"));
            Assert.True(access.CanReadLocalFile(active.SourceId, "hello.txt", hash));
            Assert.False(access.CanReadLocalFile(active.SourceId, "hello.txt", new string('0', 64)));
            Assert.Throws<ArgumentException>(() => access.CanReadLocalFile(active.SourceId, "../outside", hash));
            string deniedPath = Path.Combine(sourceRoot, "hello.txt");
            var deniedInfo = new FileInfo(deniedPath);
            var originalAcl = System.IO.FileSystemAclExtensions.GetAccessControl(deniedInfo);
            var deniedAcl = System.IO.FileSystemAclExtensions.GetAccessControl(deniedInfo);
            using var currentUser = System.Security.Principal.WindowsIdentity.GetCurrent();
            deniedAcl.AddAccessRule(new System.Security.AccessControl.FileSystemAccessRule(currentUser.User!,
                System.Security.AccessControl.FileSystemRights.FullControl, System.Security.AccessControl.AccessControlType.Deny));
            try
            {
                System.IO.FileSystemAclExtensions.SetAccessControl(deniedInfo, deniedAcl);
                Assert.False(access.CanReadAsService(active.SourceId, "hello.txt"));
                Assert.ThrowsAny<Exception>(() => access.CanReadLocalFile(active.SourceId, "hello.txt", hash));
                await Assert.ThrowsAsync<IOException>(() => access.ExecuteAsync(
                    active.SourceId, "stat", "hello.txt", null, null, default));
            }
            finally { deniedAcl.SetSecurityDescriptorBinaryForm(originalAcl.GetSecurityDescriptorBinaryForm(), System.Security.AccessControl.AccessControlSections.Access); System.IO.FileSystemAclExtensions.SetAccessControl(deniedInfo, deniedAcl); }
            JsonElement inspect = JsonSerializer.SerializeToElement(await access.ExecuteAsync(active.SourceId, "inspect", ".", null, null, default));
            string generation = inspect.GetProperty("generation").GetString()!;
            var streamedEntries = new List<StorageDirectoryEntry>();
            await foreach (StorageDirectoryEntry entry in access.ListDirectoryAsync(
                active.SourceId, ".", default))
                streamedEntries.Add(entry);
            Assert.Equal(3, streamedEntries.Count);
            Assert.Contains(streamedEntries, entry => entry.RelativePath == "hello.txt" && !entry.IsDirectory);
            JsonElement listing = JsonSerializer.SerializeToElement(await access.ExecuteAsync(active.SourceId, "children", ".", generation, null, default));
            Assert.Equal(3, listing.GetProperty("entries").GetArrayLength());
            JsonElement longListing = JsonSerializer.SerializeToElement(await access.ExecuteAsync(active.SourceId, "children", longFolder, generation, null, default));
            Assert.Single(longListing.GetProperty("entries").EnumerateArray());
            JsonElement stat = JsonSerializer.SerializeToElement(await access.ExecuteAsync(
                active.SourceId, "stat", "hello.txt", generation, null, default));
            Assert.Equal(64, stat.GetProperty("etag").GetString()!.Length);
            StorageContent streamed = await access.OpenContentAsync(active.SourceId, "hello.txt", default);
            await using (streamed.Stream)
            using (var reader = new StreamReader(streamed.Stream))
                Assert.Equal("hello", await reader.ReadToEndAsync());
            Assert.Equal(stat.GetProperty("etag").GetString(), streamed.EntityTag);
            Directory.CreateDirectory(Path.Combine(sourceRoot, "a"));
            File.WriteAllText(Path.Combine(sourceRoot, "a", "z.txt"), "z");
            File.WriteAllText(Path.Combine(sourceRoot, "a.txt"), "a");
            string scanDeniedPath = Path.Combine(sourceRoot, "denied.txt");
            File.WriteAllText(scanDeniedPath, "denied");
            var scanDeniedInfo = new FileInfo(scanDeniedPath);
            var scanDeniedOriginalAcl = System.IO.FileSystemAclExtensions.GetAccessControl(scanDeniedInfo);
            var scanDeniedAcl = System.IO.FileSystemAclExtensions.GetAccessControl(scanDeniedInfo);
            using var scanUser = System.Security.Principal.WindowsIdentity.GetCurrent();
            scanDeniedAcl.AddAccessRule(new System.Security.AccessControl.FileSystemAccessRule(scanUser.User!,
                System.Security.AccessControl.FileSystemRights.FullControl, System.Security.AccessControl.AccessControlType.Deny));
            System.IO.FileSystemAclExtensions.SetAccessControl(scanDeniedInfo, scanDeniedAcl);
            var ordered = new List<string>();
            try
            {
                await foreach (var entry in access.ScanFilesAsync(active.SourceId, ".", [], null, default))
                {
                    ordered.Add(entry.RelativePath);
                    // A paused network reader must not hold the source content gate.
                    var content = await access.OpenContentAsync(active.SourceId, "hello.txt", default);
                    await content.Stream.DisposeAsync();
                }
            }
            finally
            {
                scanDeniedAcl.SetSecurityDescriptorBinaryForm(scanDeniedOriginalAcl.GetSecurityDescriptorBinaryForm(),
                    System.Security.AccessControl.AccessControlSections.Access);
                System.IO.FileSystemAclExtensions.SetAccessControl(scanDeniedInfo, scanDeniedAcl);
            }
            Assert.Equal(new[] { "a/z.txt", "a.txt", longFolder + "/" + longFile, "hello.txt" }, ordered);
            File.Delete(scanDeniedPath);
            File.Delete(Path.Combine(sourceRoot, "a.txt"));
            var resumed = new List<string>();
            await foreach (var entry in access.ScanFilesAsync(active.SourceId, ".", [], "a.txt", default))
                resumed.Add(entry.RelativePath);
            Assert.Equal(ordered.Skip(2), resumed);
            var excluded = new List<string>();
            await foreach (var entry in access.ScanFilesAsync(active.SourceId, ".", ["a"], null, default))
                excluded.Add(entry.RelativePath);
            Assert.DoesNotContain("a/z.txt", excluded);
            File.WriteAllText(Path.Combine(sourceRoot, "first.pdf"), "pdf");
            File.WriteAllText(Path.Combine(sourceRoot, "a", "nested.PDF"), "pdf");
            Directory.CreateDirectory(Path.Combine(sourceRoot, "cache"));
            File.WriteAllText(Path.Combine(sourceRoot, "cache", "ignored.pdf"), "pdf");
            using (var lockedText = File.Open(Path.Combine(sourceRoot, "hello.txt"), FileMode.Open,
                       FileAccess.ReadWrite, FileShare.None))
            using (var lockedExcluded = File.Open(Path.Combine(sourceRoot, "cache", "ignored.pdf"), FileMode.Open,
                       FileAccess.ReadWrite, FileShare.None))
            {
                var pdfs = new List<string>();
                await foreach (var entry in access.ScanFilesAsync(active.SourceId, ".", [], null, default,
                    ["*.pdf"], ["cache/**"])) pdfs.Add(entry.RelativePath);
                Assert.Equal(new[] { "a/nested.PDF", "first.pdf" }, pdfs);
                var resumedPdfs = new List<string>();
                await foreach (var entry in access.ScanFilesAsync(active.SourceId, ".", [], pdfs[0], default,
                    ["*.pdf"], ["cache/**"])) resumedPdfs.Add(entry.RelativePath);
                Assert.Equal(new[] { "first.pdf" }, resumedPdfs);
            }
            JsonElement missing = JsonSerializer.SerializeToElement(await access.ExecuteAsync(active.SourceId, "stat", "missing.txt", null, null, default));
            Assert.False(missing.GetProperty("exists").GetBoolean());
            Assert.True(missing.GetProperty("confirmedMissing").GetBoolean());
            JsonElement missingParent = JsonSerializer.SerializeToElement(await access.ExecuteAsync(
                active.SourceId, "stat", "missing/sub/file.txt", null, null, default));
            Assert.True(missingParent.GetProperty("confirmedMissing").GetBoolean());
            await Assert.ThrowsAsync<IOException>(() => access.ExecuteAsync(active.SourceId, "inspect", ".", "stale", null, default));
            await manager.DeactivateAsync(active.SourceId, active.Revision, default);
            await Assert.ThrowsAsync<IOException>(() => access.OpenContentAsync(active.SourceId, "hello.txt", default));
        }
        finally { Directory.Delete(directory, true); }
    }
}
