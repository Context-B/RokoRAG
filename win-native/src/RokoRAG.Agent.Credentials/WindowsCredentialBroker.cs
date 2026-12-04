// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Runtime.Versioning;
using System.Security.Cryptography;

namespace RokoRAG.Agent.Credentials;

[SupportedOSPlatform("windows")]
public sealed class WindowsCredentialBroker(Guid? instance = null) : IWritableCredentialBroker
{
    private string? Owner => instance is Guid id ? $"RokoRAG Native {id:D}" : null;

    // Credential Manager is scoped to the service logon. Never inspect blobs or
    // remove a pre-existing credential merely because its target uses our prefix.
    public void RemoveOwnedCredentials()
    {
        if (Owner == null) throw new InvalidOperationException("Missing Native instance identity.");
        if (!CredEnumerateW("RokoRAG/*", 0, out uint count, out IntPtr entries))
        {
            int error = Marshal.GetLastWin32Error();
            if (error == 1168) return;
            throw new Win32Exception(error);
        }
        try
        {
            for (int i = 0; i < count; i++)
            {
                var item = Marshal.PtrToStructure<NativeCredential>(Marshal.ReadIntPtr(entries, i * IntPtr.Size));
                if (item.Type == 1 && item.Comment == Owner && !CredDeleteW(item.TargetName, item.Type, 0))
                    throw new Win32Exception(Marshal.GetLastWin32Error());
            }
        }
        finally { CredFree(entries); }
    }
    public sealed record EncryptionKeyInfo(Guid InstallationId, string Purpose, DateTimeOffset LastWritten);

    public static EncryptionKeyInfo? DescribeEncryptionKey(string target, long lastWritten)
    {
        string[] parts = target.Split('/');
        if (parts.Length != 4 || parts[0] != "RokoRAG" || parts[1] != "EncryptionKey" ||
            !Guid.TryParse(parts[2], out Guid id) || id == Guid.Empty ||
            parts[3] is not ("database-tde-keyring" or "backup-repository-passphrase")) return null;
        return new(id, parts[3], DateTimeOffset.FromFileTime(lastWritten));
    }

    // Enumerate in the Native service account. Never copy credential blobs into the result.
    public IReadOnlyList<EncryptionKeyInfo> ListEncryptionKeys()
    {
        if (!CredEnumerateW("RokoRAG/EncryptionKey/*", 0, out uint count, out IntPtr entries))
        {
            int error = Marshal.GetLastWin32Error();
            if (error == 1168) return [];
            throw new Win32Exception(error);
        }
        try
        {
            List<EncryptionKeyInfo> result = [];
            for (int index = 0; index < count; index++)
            {
                var credential = Marshal.PtrToStructure<NativeCredential>(Marshal.ReadIntPtr(entries, index * IntPtr.Size));
                if (DescribeEncryptionKey(credential.TargetName, credential.LastWritten) is { } item) result.Add(item);
            }
            return result.OrderBy(item => item.InstallationId).ThenBy(item => item.Purpose).ToArray();
        }
        finally { CredFree(entries); }
    }

    public ValueTask StoreAsync(CredentialRequest request, string username,
        ReadOnlyMemory<byte> secret, CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if ((request.Purpose != CredentialPurpose.ProviderApiKey && string.IsNullOrWhiteSpace(username)) ||
            secret.IsEmpty || secret.Length > (request.Purpose is CredentialPurpose.ProviderApiKey or CredentialPurpose.EnterpriseDirectory or CredentialPurpose.EncryptionKey ? 2560 : 512))
            throw new ArgumentException("A username and password are required.");
        byte[] bytes = secret.ToArray();
        GCHandle handle = GCHandle.Alloc(bytes, GCHandleType.Pinned);
        try
        {
            NativeCredential credential = new()
            {
                Type = 1, TargetName = Target(request), Comment = Owner, UserName = username.Trim(),
                CredentialBlobSize = (uint)bytes.Length,
                CredentialBlob = handle.AddrOfPinnedObject(), Persist = 2
            };
            if (!CredWriteW(ref credential, 0)) throw new Win32Exception();
        }
        finally { handle.Free(); CryptographicOperations.ZeroMemory(bytes); }
        return ValueTask.CompletedTask;
    }

    public ValueTask<ICredentialLease> AcquireAsync(CredentialRequest request,
        CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        if (!CredReadW(Target(request), 1, 0, out IntPtr pointer))
        {
            int error = Marshal.GetLastWin32Error();
            if (error == 1168) // ERROR_NOT_FOUND
                throw new CredentialNotFoundException("No credential is stored for this source.");
            throw new Win32Exception(error);
        }
        try
        {
            NativeCredential value = Marshal.PtrToStructure<NativeCredential>(pointer);
            byte[] secret = new byte[value.CredentialBlobSize];
            if (secret.Length > 0) Marshal.Copy(value.CredentialBlob, secret, 0, secret.Length);
            return ValueTask.FromResult<ICredentialLease>(new Lease(value.UserName ?? string.Empty, secret, value.LastWritten.ToString(System.Globalization.CultureInfo.InvariantCulture)));
        }
        finally { CredFree(pointer); }
    }

    private static string Target(CredentialRequest request) =>
        $"RokoRAG/{request.Purpose}/{request.ResourceId:D}/{request.CredentialAlias}";

    private sealed class Lease(string username, byte[] secret, string version) : ICredentialLease
    {
        public string Username { get; } = username;
        public ReadOnlyMemory<byte> Secret => secret;
        public string Version { get; } = version;
        public ValueTask DisposeAsync() { CryptographicOperations.ZeroMemory(secret); return ValueTask.CompletedTask; }
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct NativeCredential
    {
        public uint Flags, Type;
        public string TargetName;
        public string? Comment;
        public long LastWritten;
        public uint CredentialBlobSize;
        public IntPtr CredentialBlob;
        public uint Persist, AttributeCount;
        public IntPtr Attributes;
        public string? TargetAlias;
        public string UserName;
    }

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredWriteW(ref NativeCredential credential, uint flags);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredReadW(string target, uint type, uint flags, out IntPtr credential);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredDeleteW(string target, uint type, uint flags);
    [DllImport("advapi32.dll")] private static extern void CredFree(IntPtr buffer);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool CredEnumerateW(string filter, uint flags, out uint count, out IntPtr credentials);
}
