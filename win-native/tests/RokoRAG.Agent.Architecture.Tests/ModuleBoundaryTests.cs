// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.FileAuthz;
using RokoRAG.Agent.Storage;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class ModuleBoundaryTests
{
    // Credentials does not reference storage or authz.
    [Fact]
    public void Credentials_does_not_reference_storage_or_authz() =>
        AssertDoesNotReference(
            typeof(ICredentialBroker).Assembly,
            "RokoRAG.Agent.Storage",
            "RokoRAG.Agent.FileAuthz");

    // File authz does not reference storage or credentials.
    [Fact]
    public void FileAuthz_does_not_reference_storage_or_credentials() =>
        AssertDoesNotReference(
            typeof(IFileAuthorizationService).Assembly,
            "RokoRAG.Agent.Storage",
            "RokoRAG.Agent.Credentials");

    // Storage does not reference file authz.
    [Fact]
    public void Storage_does_not_reference_file_authz() =>
        AssertDoesNotReference(
            typeof(IStorageSourceCatalog).Assembly,
            "RokoRAG.Agent.FileAuthz");

    private static void AssertDoesNotReference(
        System.Reflection.Assembly assembly,
        params string[] forbiddenNames)
    {
        string[] references = assembly
            .GetReferencedAssemblies()
            .Select(reference => reference.Name ?? string.Empty)
            .ToArray();

        foreach (string forbiddenName in forbiddenNames)
        {
            Assert.DoesNotContain(forbiddenName, references);
        }
    }
}

