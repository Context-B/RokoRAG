// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.FileAuthz;

public sealed class FileAuthorizationOptions
{
    public const int MaximumBatchSize = 1000;

    public int MaxConcurrency { get; init; } = Math.Max(2, Environment.ProcessorCount);
}
