// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Credentials;

public enum CredentialPurpose
{
    Storage,
    LdapBind,
    OidcIdentityProvider,
    ProviderApiKey,
    EnterpriseDirectory,
    EncryptionKey
}

public sealed record CredentialRequest(
    Guid ResourceId,
    CredentialPurpose Purpose,
    string CredentialAlias);

public interface ICredentialLease : IAsyncDisposable
{
    string Username { get; }
    ReadOnlyMemory<byte> Secret { get; }
    string Version { get; }
}

public interface IWritableCredentialBroker : ICredentialBroker
{
    ValueTask StoreAsync(CredentialRequest request, string username,
        ReadOnlyMemory<byte> secret, CancellationToken cancellationToken);
}

public interface ICredentialBroker
{
    ValueTask<ICredentialLease> AcquireAsync(
        CredentialRequest request,
        CancellationToken cancellationToken);
}

public class CredentialUnavailableException(string message) : Exception(message);

public sealed class CredentialNotFoundException(string message) : CredentialUnavailableException(message);

public sealed class UnconfiguredCredentialBroker : ICredentialBroker
{
    public ValueTask<ICredentialLease> AcquireAsync(
        CredentialRequest request,
        CancellationToken cancellationToken) =>
        ValueTask.FromException<ICredentialLease>(
            new CredentialUnavailableException(
                "Windows Credential Manager is not configured."));
}
