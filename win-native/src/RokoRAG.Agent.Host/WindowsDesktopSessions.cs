// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Security.Cryptography;
using System.Security.Principal;

namespace RokoRAG.Agent.Host;

/// <summary>Short-lived bearer handles to verified Windows tokens. Nothing is persisted.</summary>
[System.Runtime.Versioning.SupportedOSPlatform("windows")]
public sealed class WindowsDesktopSessions : IDisposable
{
    public const string Prefix = "rrw1_";
    public const int LifetimeSeconds = 300;
    private readonly object gate = new();
    private readonly Dictionary<string, Entry> sessions = new(StringComparer.Ordinal);
    private readonly TimeProvider clock;
    private readonly int capacity;
    private readonly Timer cleanup;
    private bool disposed;
    private sealed record Entry(WindowsIdentity Identity, DateTimeOffset Expires);

    public WindowsDesktopSessions(TimeProvider? clock = null, int capacity = 1024)
    {
        this.clock = clock ?? TimeProvider.System;
        this.capacity = capacity;
        cleanup = new Timer(_ => { lock (gate) Prune(); }, null, TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(15));
    }
    private void Prune()
    {
        foreach (var pair in sessions.Where(p => p.Value.Expires <= clock.GetUtcNow()).ToArray())
        { sessions.Remove(pair.Key); pair.Value.Identity.Dispose(); }
    }
    public string Issue(WindowsIdentity identity)
    {
        if (identity.User is null || identity.IsAnonymous || identity.IsGuest || identity.IsSystem ||
            identity.ImpersonationLevel < TokenImpersonationLevel.Impersonation)
            throw new UnauthorizedAccessException();
        lock (gate)
        {
            ObjectDisposedException.ThrowIf(disposed, this);
            Prune();
            if (sessions.Count >= capacity) throw new InvalidOperationException("Windows session capacity reached.");
            string token = Prefix + Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
            sessions.Add(token, new((WindowsIdentity)identity.Clone(), clock.GetUtcNow().AddSeconds(LifetimeSeconds)));
            return token;
        }
    }
    public WindowsIdentity? Acquire(string token)
    {
        lock (gate)
        {
            if (disposed) return null;
            Prune();
            return sessions.TryGetValue(token, out var entry) ? (WindowsIdentity)entry.Identity.Clone() : null;
        }
    }
    public void Revoke()
    {
        lock (gate)
        {
            foreach (var entry in sessions.Values) entry.Identity.Dispose();
            sessions.Clear();
        }
    }
    public void Dispose()
    {
        lock (gate) { disposed = true; Revoke(); }
        cleanup.Dispose();
    }
}
