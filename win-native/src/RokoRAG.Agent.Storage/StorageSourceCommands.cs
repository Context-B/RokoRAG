// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

public sealed record CreateStorageSource(
    string DisplayName,
    StorageProviderKind Provider,
    StorageLocatorKind LocatorKind,
    string ConfiguredPath,
    StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId,
    ulong ExpectedConfigurationRevision);

public sealed record UpdateStorageSource(
    Guid SourceId,
    ulong ExpectedSourceRevision,
    string? DisplayName = null,
    StorageProviderKind? Provider = null,
    StorageLocatorKind? LocatorKind = null,
    string? ConfiguredPath = null,
    StorageAuthenticationMode? AuthenticationMode = null,
    Guid? CredentialId = null,
    bool ReplaceCredentialId = false);

public sealed record DesiredStorageSource(
    Guid SourceId,
    string DisplayName,
    StorageProviderKind Provider,
    StorageLocatorKind LocatorKind,
    string ConfiguredPath,
    StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId,
    ulong Revision,
    bool DesiredActive);

public sealed class StorageSourceValidationException(
    string message,
    IReadOnlyDictionary<string, string>? errors = null) : Exception(message)
{
    public IReadOnlyDictionary<string, string> Errors { get; } =
        errors ?? new Dictionary<string, string>();
}

public sealed class StorageSourceNotFoundException(Guid sourceId)
    : Exception($"Storage source '{sourceId:D}' was not found.");

public sealed class StorageSourceConflictException(string message) : Exception(message);

public sealed class StorageSourcePreconditionException(string message) : Exception(message);

public sealed class StorageStateUnavailableException(string message, Exception? inner = null)
    : Exception(message, inner);
