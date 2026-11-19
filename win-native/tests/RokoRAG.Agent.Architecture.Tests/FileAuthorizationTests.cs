// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Security.Principal;
using System.Security.AccessControl;
using Microsoft.Extensions.Logging.Abstractions;
using RokoRAG.Agent.FileAuthz;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class FileAuthorizationTests : IDisposable
{
    private readonly string directory = Path.Combine(Path.GetTempPath(),
        "rokorag-file-authz-tests", Guid.NewGuid().ToString("N"));

    // Current user can read an accessible file and missing file is indeterminate.
    [Fact]
    public async Task Current_user_can_read_an_accessible_file_and_missing_file_is_indeterminate()
    {
        if (!OperatingSystem.IsWindows()) return;
        Directory.CreateDirectory(directory);
        string readable = Path.Combine(directory, "readable.txt");
        await File.WriteAllTextAsync(readable, "test");
        string sid = WindowsIdentity.GetCurrent().User!.Value;
        using WindowsFileAuthorizationService service = new(
            NullLogger<WindowsFileAuthorizationService>.Instance,
            new FileAuthorizationOptions { MaxConcurrency = 2 });

        IReadOnlyList<FileAuthorizationDecision> decisions = await service.AuthorizeAsync(sid,
            [new(readable, "read"), new(Path.Combine(directory, "missing.txt"), "read")], default);

        Assert.Equal(FileAuthorizationResult.Allow, decisions[0].Result);
        Assert.Equal("READ_ALLOWED", decisions[0].Reason);
        Assert.Equal(FileAuthorizationResult.Indeterminate, decisions[1].Result);
        Assert.Equal("PATH_NOT_FOUND", decisions[1].Reason);
    }

    // Directory read honors group allow and explicit user deny.
    [Fact]
    public async Task Directory_read_honors_group_allow_and_explicit_user_deny()
    {
        if (!OperatingSystem.IsWindows()) return;
        Directory.CreateDirectory(directory);
        var info = new DirectoryInfo(directory);
        var original = info.GetAccessControl();
        var user = WindowsIdentity.GetCurrent().User!;
        using WindowsFileAuthorizationService service = new(NullLogger<WindowsFileAuthorizationService>.Instance);
        try
        {
            var acl = new DirectorySecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(WellKnownSidType.WorldSid, null),
                FileSystemRights.ReadAndExecute, AccessControlType.Allow));
            info.SetAccessControl(acl);
            var allowed = await service.AuthorizeAsync(user.Value, [new(directory, "read")], default);
            Assert.Equal(FileAuthorizationResult.Allow, allowed[0].Result);
            acl.AddAccessRule(new FileSystemAccessRule(user, FileSystemRights.ListDirectory, AccessControlType.Deny));
            info.SetAccessControl(acl);
            var denied = await service.AuthorizeAsync(user.Value, [new(directory, "read")], default);
            Assert.Equal(FileAuthorizationResult.Deny, denied[0].Result);
        }
        finally
        {
            var restored = new DirectorySecurity();
            restored.SetSecurityDescriptorSddlForm(original.GetSecurityDescriptorSddlForm(AccessControlSections.Access),
                AccessControlSections.Access);
            info.SetAccessControl(restored);
        }
    }

    // Invalid SID and unsupported access are rejected.
    [Fact]
    public async Task Invalid_sid_and_unsupported_access_are_rejected()
    {
        if (!OperatingSystem.IsWindows()) return;
        using WindowsFileAuthorizationService service = new(
            NullLogger<WindowsFileAuthorizationService>.Instance);
        await Assert.ThrowsAsync<ArgumentException>(() => service.AuthorizeAsync("not-a-sid",
            [new(@"C:\file.txt", "read")], default).AsTask());
        string sid = WindowsIdentity.GetCurrent().User!.Value;
        await Assert.ThrowsAsync<ArgumentException>(() => service.AuthorizeAsync(sid,
            [new(@"C:\file.txt", "write")], default).AsTask());
    }

    public void Dispose()
    {
        string root = Path.GetFullPath(Path.Combine(Path.GetTempPath(), "rokorag-file-authz-tests")) +
            Path.DirectorySeparatorChar;
        string fullPath = Path.GetFullPath(directory);
        if (Directory.Exists(fullPath) && fullPath.StartsWith(root, StringComparison.OrdinalIgnoreCase))
            Directory.Delete(fullPath, recursive: true);
    }
}
