// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Security.Cryptography;
using System.Text;

namespace RokoRAG.Agent.Credentials;

public static class ProviderCredentials
{
    // Binding is part of the OS credential target: a changed endpoint cannot reuse
    // a key without another local authorization. No provider key leaves this purpose.
    public static CredentialRequest Request(Guid id, string endpoint)
    {
        if (id == Guid.Empty || !Uri.TryCreate(endpoint, UriKind.Absolute, out Uri? uri) ||
            (uri.Scheme != "https" && uri.Scheme != "http") ||
            !string.IsNullOrEmpty(uri.UserInfo) || !string.IsNullOrEmpty(uri.Query) ||
            !string.IsNullOrEmpty(uri.Fragment))
            throw new ArgumentException("Invalid provider credential binding.");
        string digest = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(endpoint)));
        return new(id, CredentialPurpose.ProviderApiKey, digest);
    }
}
