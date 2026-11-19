// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Security.AccessControl;
using System.Security.Principal;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class WindowsStorageBindingTests
{
    // Empty directory passes without write permission and denied enumeration is
    // reported.
    [Fact]
    public async Task Empty_directory_passes_without_write_permission_and_denied_enumeration_is_reported()
    {
        if (!OperatingSystem.IsWindows()) return;
        string path = Path.Combine(Path.GetTempPath(), "rokorag-read-only-probe-" + Guid.NewGuid());
        DirectoryInfo directory = Directory.CreateDirectory(path);
        DirectorySecurity original = directory.GetAccessControl();
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        StorageSource source = new(Guid.NewGuid(), "test", StorageProviderKind.LocalNtfs, StorageLocatorKind.LocalPath,
            path, StorageAuthenticationMode.ServiceContext, null, 1, StorageSourceLifecycle.Inactive);
        WindowsStorageBindingService provider = new();
        try
        {
            DirectorySecurity readOnly = directory.GetAccessControl();
            readOnly.AddAccessRule(new FileSystemAccessRule(identity.User!, FileSystemRights.Write, AccessControlType.Deny));
            directory.SetAccessControl(readOnly);
            Assert.Throws<UnauthorizedAccessException>(() => File.WriteAllText(Path.Combine(path, "forbidden"), "test"));
            StorageSourceStatus healthy = await provider.ProbeAsync(source, default);
            Assert.Equal(StorageHealth.Healthy, healthy.Health);
            Assert.True(healthy.Evidence!.EnumerationSucceeded);
            Assert.Equal(identity.Name, healthy.Evidence.Account);
            Assert.Empty(Directory.GetFileSystemEntries(path));

            DirectorySecurity denied = directory.GetAccessControl();
            denied.AddAccessRule(new FileSystemAccessRule(identity.User!, FileSystemRights.ListDirectory, AccessControlType.Deny));
            directory.SetAccessControl(denied);
            Assert.Equal("ACCESS_DENIED", (await provider.ProbeAsync(source, default)).ReasonCode);
        }
        finally
        {
            DirectorySecurity restored = new();
            restored.SetSecurityDescriptorBinaryForm(original.GetSecurityDescriptorBinaryForm(), AccessControlSections.Access);
            directory.SetAccessControl(restored);
            Directory.Delete(path, true);
        }
        Assert.Equal("PATH_NOT_FOUND", (await provider.ProbeAsync(source, default)).ReasonCode);
        Assert.Equal("CREDENTIAL_REQUIRED", (await provider.ProbeAsync(source with
        { AuthenticationMode = StorageAuthenticationMode.StoredCredential, CredentialId = Guid.NewGuid() }, default)).ReasonCode);
    }
}
