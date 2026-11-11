// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Host;

public sealed class AgentOptions
{
    public string DataDirectory { get; init; } =
        Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "RokoRAG",
            "WinAgent");

    public AgentEndpointOptions Endpoints { get; init; } = new();
}

public sealed class AgentEndpointOptions
{
    public int ManagementPort { get; init; } = 7443;
    public int GrpcPort { get; init; } = 7444;
    public int RegistrationPort { get; init; } = 7446;
    public string RegistrationBindAddress { get; init; } = "0.0.0.0";
    public string GrpcBindAddress { get; init; } = "0.0.0.0";
}
