// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.Extensions.Caching.Memory;

namespace RokoRAG.Agent.Host;

/// <summary>Bounded identity cache; never caches authentication or file decisions.</summary>
public sealed class ChatSidCache(TimeProvider clock, TimeSpan lifetime, int capacity = 200000) : IDisposable
{
    private static readonly System.Diagnostics.Metrics.Meter Meter = new("RokoRAG.ChatIdentity");
    private static readonly System.Diagnostics.Metrics.Counter<long> Hits = Meter.CreateCounter<long>("rokorag.sid_cache.hits");
    private static readonly System.Diagnostics.Metrics.Counter<long> Misses = Meter.CreateCounter<long>("rokorag.sid_cache.misses");
    private sealed record Entry(string Sid, DateTimeOffset Expires);
    private readonly MemoryCache entries = new(new MemoryCacheOptions { SizeLimit = capacity });
    // Fixed stripes bound synchronization memory even under arbitrary identity churn.
    private readonly SemaphoreSlim[] stripes = Enumerable.Range(0, 256).Select(_ => new SemaphoreSlim(1)).ToArray();

    public async Task<string> Resolve(string identity, Func<CancellationToken, Task<string>> lookup, CancellationToken ct)
    {
        var stripe = stripes[(uint)StringComparer.Ordinal.GetHashCode(identity) % (uint)stripes.Length];
        await stripe.WaitAsync(ct);
        try
        {
            if (entries.TryGetValue(identity, out Entry? found) && found!.Expires > clock.GetUtcNow()) { Hits.Add(1); return found.Sid; }
            Misses.Add(1);
            entries.Remove(identity);
            string sid = await lookup(ct);
            if (!System.Text.RegularExpressions.Regex.IsMatch(sid, @"^S-1-5-21-\d+-\d+-\d+-\d+$", System.Text.RegularExpressions.RegexOptions.CultureInvariant))
                throw new UnauthorizedAccessException("Directory identity unavailable.");
            entries.Set(identity, new Entry(sid, clock.GetUtcNow() + lifetime), new MemoryCacheEntryOptions { Size = 1, AbsoluteExpirationRelativeToNow = lifetime });
            return sid;
        }
        finally { stripe.Release(); }
    }

    public void Dispose() => entries.Dispose();
}
