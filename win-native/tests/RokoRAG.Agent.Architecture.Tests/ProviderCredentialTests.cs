// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Transport;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class ProviderCredentialTests
{
    // Keys are bound to exact destination and separate from storage.
    [Fact]
    public void Keys_are_bound_to_exact_destination_and_separate_from_storage()
    {
        Guid id = Guid.NewGuid();
        CredentialRequest first = ProviderCredentials.Request(id, "https://provider.test/v1");
        Assert.Equal(CredentialPurpose.ProviderApiKey, first.Purpose);
        Assert.Equal(first, ProviderCredentials.Request(id, "https://provider.test/v1"));
        Assert.NotEqual(first, ProviderCredentials.Request(id, "https://other.test/v1"));
        Assert.NotEqual(first, ProviderCredentials.Request(Guid.NewGuid(), "https://provider.test/v1"));
    }

    // Invalid bindings are rejected.
    [Theory]
    [InlineData("https://key@provider.test/v1")]
    [InlineData("https://provider.test/v1?key=secret")]
    [InlineData("https://provider.test/v1#fragment")]
    [InlineData("file:///tmp/key")]
    public void Invalid_bindings_are_rejected(string endpoint) =>
        Assert.Throws<ArgumentException>(() => ProviderCredentials.Request(Guid.NewGuid(), endpoint));

    // Only the application role can store check and resolve provider credentials.
    [Fact]
    public void Only_the_application_role_can_store_check_and_resolve_provider_credentials()
    {
        ApplicationAuthorizationPolicy policy = new();
        foreach (string role in new[] { "application", "console", "litellm", "mcp-tunnel", "indexer", "unknown" })
        {
            string identity = role;
            Assert.Equal(role == "application", policy.IsAllowed(identity, "/rokorag.native.v1.ProviderCredential/Resolve"));
            Assert.Equal(role == "application", policy.IsAllowed(identity, "/rokorag.native.v1.ProviderCredential/Store"));
            Assert.Equal(role == "application", policy.IsAllowed(identity, "/rokorag.native.v1.ProviderCredential/Status"));
        }
    }
}
