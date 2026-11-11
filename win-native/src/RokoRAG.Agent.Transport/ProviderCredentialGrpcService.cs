// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Google.Protobuf;
using Grpc.Core;
using RokoRAG.Agent.Credentials;
using System.Security.Cryptography;
using System.ComponentModel;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Transport;

public sealed class ProviderCredentialGrpcService(IWritableCredentialBroker credentials) : ProviderCredential.ProviderCredentialBase
{
    private static CredentialRequest Binding(ProviderCredentialRequest request)
    {
        try { return ProviderCredentials.Request(Guid.Parse(request.CredentialId), request.Endpoint); }
        catch (Exception error) when (error is ArgumentException or FormatException)
        { throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid provider binding.")); }
    }

    public override async Task<ProviderCredentialStatus> Store(StoreProviderCredentialRequest request, ServerCallContext context)
    {
        CredentialRequest binding = Binding(new() { CredentialId = request.CredentialId, Endpoint = request.Endpoint });
        if (request.Secret.Length is 0 or > 2560)
            throw new RpcException(new Status(StatusCode.InvalidArgument, "An API key of at most 2560 bytes is required."));
        byte[] secret = request.Secret.ToByteArray();
        request.Secret = ByteString.Empty;
        try
        {
            await credentials.StoreAsync(binding, "", secret, context.CancellationToken);
            return new() { Available = true };
        }
        catch (Exception error) when (error is ArgumentException or Win32Exception or CredentialUnavailableException)
        { throw new RpcException(new Status(StatusCode.Unavailable, "Provider credential could not be stored.")); }
        finally { CryptographicOperations.ZeroMemory(secret); }
    }

    public override async Task<ProviderCredentialStatus> Status(ProviderCredentialRequest request, ServerCallContext context)
    {
        CredentialRequest binding = Binding(request);
        try {
            await using ICredentialLease lease = await credentials.AcquireAsync(binding, context.CancellationToken);
            return new() { Available = true, Version = lease.Version };
        }
        catch (CredentialUnavailableException) { return new() { Available = false }; }
    }

    public override async Task<ProviderSecret> Resolve(ProviderCredentialRequest request, ServerCallContext context)
    {
        CredentialRequest binding = Binding(request);
        try {
            await using ICredentialLease lease = await credentials.AcquireAsync(binding, context.CancellationToken);
            return new() { Secret = ByteString.CopyFrom(lease.Secret.Span), Version = lease.Version };
        }
        catch (CredentialUnavailableException)
        { throw new RpcException(new Status(StatusCode.FailedPrecondition, "Provider credential unavailable.")); }
    }
}
