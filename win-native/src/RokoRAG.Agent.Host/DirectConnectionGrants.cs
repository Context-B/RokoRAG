// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
using System.Text.Json;

namespace RokoRAG.Agent.Host;

/// <summary>Consent belongs to an OAuth registration, never a workstation address.</summary>
public sealed class DirectConnectionGrants
{
    public sealed record Grant(string Id, string ClientId, string Name, DateTimeOffset AuthorizedAt);
    private sealed record Saved(string Key, string Owner, Grant[] Connections);
    private readonly string path, key;
    private string? owner;
    private readonly Dictionary<string, Grant> grants = new(StringComparer.Ordinal);
    public DirectConnectionGrants(string path, string key, string? owner)
    {
        this.path = path; this.key = key; this.owner = owner;
        if (!File.Exists(path)) return;
        // A damaged consent file must not silently re-enable any access.
        var saved = JsonSerializer.Deserialize<Saved>(File.ReadAllText(path));
        if (saved is null || saved.Key != key || owner is null || saved.Owner != owner) return;
        foreach (var grant in saved.Connections) grants.Add(grant.Id, grant);
    }
    public Grant[] List() => grants.Values.OrderBy(g => g.AuthorizedAt).ToArray();
    public Grant? ForClient(string clientId) => grants.Values.FirstOrDefault(g => g.ClientId == clientId);
    public bool Matches(string subject, string? clientId) => grants.TryGetValue(subject, out var grant) && grant.ClientId == clientId;
    public void Add(string subject, string clientId, string name, string ownerSid)
    {
        var grant = new Grant(subject, clientId, name, DateTimeOffset.UtcNow);
        Save(grants.Values.Append(grant).ToArray(), ownerSid);
        owner = ownerSid;
        grants.Add(subject, grant);
    }
    public bool Rename(string id, string name)
    {
        name = name.Trim();
        if (name.Length is < 1 or > 100 || name.Any(char.IsControl)) throw new ArgumentException("Invalid connection name.");
        if (!grants.TryGetValue(id, out var grant)) return false;
        var replacement = grant with { Name = name };
        Save(grants.Values.Select(g => g.Id == id ? replacement : g).ToArray(), owner!);
        grants[id] = replacement;
        return true;
    }
    public bool Revoke(string id)
    {
        if (!grants.ContainsKey(id)) return false;
        Save(grants.Values.Where(g => g.Id != id).ToArray(), owner!);
        grants.Remove(id);
        return true;
    }
    public void Clear()
    {
        File.Delete(path);
        grants.Clear();
    }
    private void Save(Grant[] entries, string ownerSid)
    {
        string temporary = path + ".tmp-" + Guid.NewGuid().ToString("N");
        try
        {
            using (var output = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(output, new Saved(key, ownerSid, entries));
                output.Flush(true);
            }
            File.Move(temporary, path, true);
        }
        finally { File.Delete(temporary); }
    }
}
