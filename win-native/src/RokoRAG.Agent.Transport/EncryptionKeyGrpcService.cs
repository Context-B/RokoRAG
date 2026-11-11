// SPDX-License-Identifier: GPL-3.0-only
using System.ComponentModel;
using System.Security.Cryptography;
using Google.Protobuf;
using Grpc.Core;
using RokoRAG.Agent.Credentials;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Transport;

public sealed class EncryptionKeyGrpcService(IWritableCredentialBroker credentials) : EncryptionKey.EncryptionKeyBase
{
    private static CredentialRequest Binding(string installation, EncryptionKeyPurpose purpose)
    {
        if (!Guid.TryParse(installation, out Guid id) || id == Guid.Empty)
            throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid installation identity."));
        string alias = purpose switch {
            EncryptionKeyPurpose.DatabaseTdeKeyring => "database-tde-keyring",
            EncryptionKeyPurpose.BackupRepositoryPassphrase => "backup-repository-passphrase",
            _ => throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid encryption key purpose."))
        };
        return new(id, CredentialPurpose.EncryptionKey, alias);
    }

    private static RpcException Unavailable() =>
        new(new Status(StatusCode.Unavailable, "Native encryption key storage is unavailable."));

    public override async Task<EncryptionKeyStatus> StoreOnce(StoreEncryptionKeyRequest request, ServerCallContext context)
    {
        byte[] secret = request.Secret.ToByteArray();
        request.Secret = ByteString.Empty;
        try
        {
            CredentialRequest binding = Binding(request.InstallationId, request.Purpose);
            if (secret.Length is 0 or > 2560)
                throw new RpcException(new Status(StatusCode.InvalidArgument, "An encryption key of 1–2560 bytes is required."));
            await credentials.StoreOnceAsync(binding, "RokoRAG encryption", secret, context.CancellationToken);
            return new() { Available = true };
        }
        catch (InvalidOperationException)
        { throw new RpcException(new Status(StatusCode.AlreadyExists, "A different encryption key exists; it was not replaced.")); }
        catch (Exception error) when (error is Win32Exception or CredentialUnavailableException)
        { throw Unavailable(); }
        finally { CryptographicOperations.ZeroMemory(secret); }
    }

    public override async Task<EncryptionKeyStatus> Status(EncryptionKeyRequest request, ServerCallContext context)
    {
        CredentialRequest binding = Binding(request.InstallationId, request.Purpose);
        try
        {
            await using ICredentialLease lease = await credentials.AcquireAsync(binding, context.CancellationToken);
            return new() { Available = true };
        }
        catch (CredentialNotFoundException) { return new() { Available = false }; }
        catch (Exception error) when (error is Win32Exception or CredentialUnavailableException)
        { throw Unavailable(); }
    }

    public override async Task<EncryptionKeySecret> Resolve(EncryptionKeyRequest request, ServerCallContext context)
    {
        CredentialRequest binding = Binding(request.InstallationId, request.Purpose);
        try
        {
            await using ICredentialLease lease = await credentials.AcquireAsync(binding, context.CancellationToken);
            return new() { Secret = ByteString.CopyFrom(lease.Secret.Span) };
        }
        catch (CredentialNotFoundException)
        { throw new RpcException(new Status(StatusCode.NotFound, "The encryption key is missing.")); }
        catch (Exception error) when (error is Win32Exception or CredentialUnavailableException)
        { throw Unavailable(); }
    }
}
