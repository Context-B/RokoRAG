// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.FileAuthz;

public interface IChatIdentityResolver
{
    Task<string?> ResolveSidAsync(string provider, string token, CancellationToken cancellationToken);

    // Null means this is a legacy identity. Windows session tokens must fail closed
    // when expired, rather than falling back to SID-only authorization.
    Task<IReadOnlyList<FileAuthorizationDecision>?> AuthorizeWindowsAsync(string provider, string token,
        IReadOnlyList<FileAuthorizationRequest> requests, CancellationToken cancellationToken) =>
        Task.FromResult<IReadOnlyList<FileAuthorizationDecision>?>(null);
}
