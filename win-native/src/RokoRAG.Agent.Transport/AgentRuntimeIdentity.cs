// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Transport;

public static class AgentRuntimeIdentity
{
    public const string ContractVersion = "rokorag.native.v1";

    public static readonly string[] Capabilities =
    [
        "agent-control",
        "storage-data",
        "file-authorization",
        "credential-broker"
    ];
}
