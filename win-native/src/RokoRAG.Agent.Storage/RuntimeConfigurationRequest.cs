// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Storage;

/// <summary>A level-triggered configuration request retained until each push succeeds.</summary>
public sealed class RuntimeConfigurationRequest
{
    private readonly object gate = new();
    private readonly HashSet<string> pending = ["roots", "chat"];
    public Guid BootId { get; } = Guid.NewGuid();

    public string[] Required
    {
        get { lock (gate) return pending.Order(StringComparer.Ordinal).ToArray(); }
    }

    public void Applied(string component)
    {
        if (component is not ("roots" or "chat"))
            throw new ArgumentException("Unknown configuration component.", nameof(component));
        lock (gate) pending.Remove(component);
    }
}
