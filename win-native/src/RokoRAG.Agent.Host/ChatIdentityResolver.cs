// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using RokoRAG.Agent.FileAuthz;

namespace RokoRAG.Agent.Host;

[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class ChatIdentityResolver(ChatRuntime openai, ClaudeChatRuntime claude, DocumentBrowserSessions documents, DirectChatRuntime? direct = null) : IChatIdentityResolver
{
    public Task<IReadOnlyList<FileAuthorizationDecision>?> AuthorizeWindowsAsync(string provider, string token,
        IReadOnlyList<FileAuthorizationRequest> requests, CancellationToken ct) => provider switch
    {
        "claude" => claude.AuthorizeWindowsAsync(token, requests, ct),
        "direct" when direct is not null => direct.AuthorizeWindowsAsync(token, requests, ct),
        _ => Task.FromResult<IReadOnlyList<FileAuthorizationDecision>?>(null)
    };
    public Task<string?> ResolveSidAsync(string provider, string token, CancellationToken ct) => provider switch
    {
        "openai" => openai.ResolveSidAsync(token, ct),
        "claude" => claude.ResolveSidAsync(token, ct),
        "direct" => direct?.ResolveSidAsync(token, ct) ?? Task.FromResult<string?>(null),
        "documents" => documents.ResolveSidAsync(token, ct),
        _ => Task.FromResult<string?>(null)
    };
}
