// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Storage;

/// <summary>Read-only directory access in the Agent account; never creates a share mapping.</summary>
public sealed class WindowsStorageBindingService(ICredentialBroker? credentialBroker = null) : IStorageBindingService
{
    public ValueTask<StorageSourceStatus> ProbeAsync(StorageSource source, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        // The manager tracks the task until Windows finishes, even after caller timeout.
        // Use a dedicated worker so a stalled share does not occupy an ASP.NET thread-pool worker.
        return new(Task.Factory.StartNew(() => Probe(source), CancellationToken.None,
            TaskCreationOptions.LongRunning, TaskScheduler.Default));
    }

    public ValueTask ReleaseAsync(StorageSource source, CancellationToken cancellationToken) => ValueTask.CompletedTask;

    private StorageSourceStatus Probe(StorageSource source)
    {
        if (!OperatingSystem.IsWindows()) return Result(StorageHealth.Error, "PLATFORM_UNSUPPORTED");
        using WindowsIdentity identity = WindowsIdentity.GetCurrent();
        string account = identity.Name;
        string kind = "Unknown";
        StorageSourceStatus Failure(StorageHealth health, string reason) => Result(health, reason,
            new StorageProbeEvidence(account, kind, false));
        if (source.AuthenticationMode == StorageAuthenticationMode.StoredCredential && source.CredentialId is not null)
        {
            if (credentialBroker is null) return Failure(StorageHealth.Unavailable, "CREDENTIAL_REQUIRED");
            try
            {
                using CancellationTokenSource timeout = new(TimeSpan.FromSeconds(10));
                ICredentialLease lease = credentialBroker.AcquireAsync(new(source.SourceId,
                    CredentialPurpose.Storage, "smb"), timeout.Token).AsTask().GetAwaiter().GetResult();
                try
                {
                    string password = Encoding.UTF8.GetString(lease.Secret.Span);
                    NetworkResource resource = new() { Scope = 2, Type = 1, DisplayType = 3,
                        Usage = 1, RemoteName = Path.GetPathRoot(source.ConfiguredPath) };
                    uint result = WNetAddConnection2W(ref resource, password, lease.Username, 0);
                    if (result != 0 && result != 1219) return Failure(StorageHealth.Unavailable, "CREDENTIAL_REJECTED");
                }
                finally { lease.DisposeAsync().AsTask().GetAwaiter().GetResult(); }
            }
            catch (CredentialUnavailableException) { return Failure(StorageHealth.Unavailable, "CREDENTIAL_REQUIRED"); }
        }
        try
        {
            string root = Path.GetPathRoot(source.ConfiguredPath)!.Replace('/', '\\');
            if (!Path.EndsInDirectorySeparator(root)) root += Path.DirectorySeparatorChar;
            uint drive = GetDriveTypeW(root);
            kind = drive switch { 2 => "Removable", 3 => "Local", 4 => "Network", 5 => "Optical", 6 => "RamDisk", _ => "Unknown" };
            if (drive is 0 or 1) return Failure(StorageHealth.Unavailable, "ROOT_UNAVAILABLE");
            if ((source.Provider == StorageProviderKind.Smb && drive != 4) ||
                (source.Provider == StorageProviderKind.LocalNtfs && drive == 4))
                return Failure(StorageHealth.Error, "PROVIDER_PATH_MISMATCH");
            // MoveNext invokes enumeration. An empty enumeration is success.
            using IEnumerator<string> entries = Directory.EnumerateFileSystemEntries(source.ConfiguredPath, "*",
                new EnumerationOptions { RecurseSubdirectories = false, IgnoreInaccessible = false, AttributesToSkip = 0 }).GetEnumerator();
            _ = entries.MoveNext();
            return Result(StorageHealth.Healthy, "DIRECTORY_ENUMERATION_SUCCEEDED",
                new StorageProbeEvidence(account, kind, true));
        }
        catch (UnauthorizedAccessException) when (source.Provider == StorageProviderKind.Smb &&
            source.AuthenticationMode == StorageAuthenticationMode.ServiceContext)
        {
            return Probe(source with { AuthenticationMode = StorageAuthenticationMode.StoredCredential,
                CredentialId = source.SourceId });
        }
        catch (UnauthorizedAccessException) { return Failure(StorageHealth.Unavailable, "ACCESS_DENIED"); }
        catch (DirectoryNotFoundException) { return Failure(StorageHealth.Unavailable, "PATH_NOT_FOUND"); }
        catch (IOException) { return Failure(StorageHealth.Unavailable, "IO_ERROR"); }
        catch (Exception error) when (error is ArgumentException or NotSupportedException)
        { return Failure(StorageHealth.Error, "INVALID_PATH"); }
    }

    private static StorageSourceStatus Result(StorageHealth health, string reason, StorageProbeEvidence? evidence = null) =>
        new(health, reason, null, null, DateTimeOffset.UtcNow, evidence);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern uint GetDriveTypeW(string rootPathName);
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct NetworkResource { public uint Scope, Type, DisplayType, Usage; public string? LocalName, RemoteName, Comment, Provider; }
    [DllImport("mpr.dll", CharSet = CharSet.Unicode)]
    private static extern uint WNetAddConnection2W(ref NetworkResource resource, string password, string username, uint flags);
}
