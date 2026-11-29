// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Host;

public sealed record ChatAuthenticationOptions
{
    public string Provider { get; init; } = "openai";
    public string DisplayName => Provider == "direct" ? "Direct MCP" : Provider == "claude" ? "Claude" : "OpenAI";
    public string ClientPrefix => Provider == "direct" ? "rokorag-direct-" : Provider == "claude" ? "rokorag-claude-" : "rokorag-chatgpt-";
    public string ApprovedClients { get; init; } = "[]";
    public DirectChatClient? ApprovedClient(string? redirect) => DirectChatClients.Parse(ApprovedClients)
        .FirstOrDefault(c => c.Enabled && c.RedirectUris.Any(r => DirectChatClients.Matches(r, redirect, c.AllowVariableLoopbackPort)));
    public bool AcceptsClient(string? id) => Provider != "direct" || id is not null && DirectChatClients.Parse(ApprovedClients)
        .Any(c => c.Enabled && id.StartsWith(DirectChatClients.Prefix(c), StringComparison.Ordinal));
    public bool AcceptsRedirect(string? value) => Provider == "direct" ? ApprovedClient(value) is not null : Provider == "claude"
        ? value == "https://claude.ai/api/mcp/auth_callback"
        : Uri.TryCreate(value, UriKind.Absolute, out var uri) && uri.Scheme == "https" &&
          uri.Host == "chatgpt.com" && uri.IsDefaultPort && uri.UserInfo.Length == 0 &&
          uri.Query.Length == 0 && uri.Fragment.Length == 0 &&
          (uri.AbsolutePath == "/connector_platform_oauth_redirect" ||
           System.Text.RegularExpressions.Regex.IsMatch(uri.AbsolutePath, @"^/connector/oauth/[A-Za-z0-9_-]+$"));
    public bool Enabled { get; init; }
    public string Issuer { get; init; } = "";
    public string RedirectUri { get; init; } = "";
    public int Port { get; init; } = 7447;
    public string TunnelResource { get; init; } = "";
    public bool PublicOAuth { get; init; }
    public string Resource => Issuer.TrimEnd('/') + "/mcp";
    public string[] Resources => [Resource];

    public void Validate()
    {
        if (!Enabled) return;
        if (Provider is not ("openai" or "claude" or "direct")) throw new InvalidOperationException("Unknown chat provider.");
        if (Provider == "direct") DirectChatClients.Parse(ApprovedClients);
        if (Provider == "openai" && !PublicOAuth)
            throw new InvalidOperationException("ChatGPT requires a configured public HTTPS connection.");
        if (Provider != "openai" && PublicOAuth)
            throw new InvalidOperationException("PublicOAuth is only used for ChatGPT.");
        if (TunnelResource.Length != 0)
            throw new InvalidOperationException("Legacy OpenAI tunnel resources are no longer supported.");
        if (!Uri.TryCreate(Issuer, UriKind.Absolute, out Uri? issuer) ||
            issuer.Scheme != "https" || issuer.IsLoopback ||
            issuer.UserInfo.Length != 0 || issuer.Query.Length != 0 || issuer.Fragment.Length != 0)
            throw new InvalidOperationException("Chat issuer must be a HTTPS token issuer URL.");
        if ((Provider is "claude" or "direct" || Provider == "openai" && PublicOAuth) &&
            ((Provider != "direct" && !issuer.IsDefaultPort) || issuer.AbsolutePath != "/"))
            throw new InvalidOperationException("Public chat issuer must be a public HTTPS origin.");
        if (RedirectUri.Length != 0 && !AcceptsRedirect(RedirectUri))
            throw new InvalidOperationException("Configure the exact ChatGPT OAuth redirect URI shown by the connection.");
        if (Port is < 1024 or > 65535)
            throw new InvalidOperationException("Chat OAuth port must be between 1024 and 65535.");
    }
}

