// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.FileAuthz;

public enum FileAuthorizationResult
{
    Allow,
    Deny,
    Indeterminate
}

public sealed record FileAuthorizationRequest(
    string Path,
    string RequestedAccess);

public sealed record FileAuthorizationDecision(
    FileAuthorizationResult Result,
    string Reason,
    DateTimeOffset ObservedAt);

public interface IFileAuthorizationService
{
    ValueTask<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(
        string userSid,
        IReadOnlyList<FileAuthorizationRequest> requests,
        CancellationToken cancellationToken);
}

public sealed class UnconfiguredFileAuthorizationService : IFileAuthorizationService
{
    public ValueTask<IReadOnlyList<FileAuthorizationDecision>> AuthorizeAsync(
        string userSid,
        IReadOnlyList<FileAuthorizationRequest> requests,
        CancellationToken cancellationToken)
    {
        IReadOnlyList<FileAuthorizationDecision> decisions = requests
            .Select(_ => new FileAuthorizationDecision(
                FileAuthorizationResult.Indeterminate,
                "Windows Authz is not configured.",
                DateTimeOffset.UtcNow))
            .ToArray();

        return ValueTask.FromResult(decisions);
    }
}
