// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

public enum StorageProviderKind
{
    LocalNtfs,
    Smb
}

public enum StorageLocatorKind
{
    LocalPath,
    UncPath,
    MappedDrive
}

public enum StorageAuthenticationMode
{
    ServiceContext,
    StoredCredential
}

public enum StorageSourceLifecycle
{
    Inactive,
    Active,
    Removed,
    Pending,
    Failed
}

public enum StorageHealth
{
    Unknown,
    Healthy,
    Unavailable,
    Error
}

public sealed record StorageSource(
    Guid SourceId,
    string DisplayName,
    StorageProviderKind Provider,
    StorageLocatorKind LocatorKind,
    string ConfiguredPath,
    StorageAuthenticationMode AuthenticationMode,
    Guid? CredentialId,
    ulong Revision,
    StorageSourceLifecycle Lifecycle,
    string? ActivationReasonCode = null);

public sealed record StorageProbeEvidence(string Account, string ResourceKind, bool EnumerationSucceeded);

public sealed record StorageSourceStatus(
    StorageHealth Health,
    string ReasonCode,
    string? SanitizedMessage,
    string? BindingGeneration,
    DateTimeOffset ObservedAt,
    StorageProbeEvidence? Evidence = null);

public sealed record StorageSourceView(
    StorageSource Source,
    StorageSourceStatus? Status);

public sealed record StorageSourceSnapshot(
    Guid AgentInstanceId,
    ulong ConfigurationRevision,
    IReadOnlyList<StorageSource> Sources);
