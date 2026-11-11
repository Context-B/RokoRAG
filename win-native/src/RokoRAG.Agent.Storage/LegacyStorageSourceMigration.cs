// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Text.Json;
using System.Text.Json.Serialization;

namespace RokoRAG.Agent.Storage;

/// <summary>Reads the former source JSON once so the paired controller can import it.</summary>
public static class LegacyStorageSourceMigration
{
    public static IReadOnlyList<StorageSource> Read(string path)
    {
        if (!File.Exists(path)) return [];
        byte[] content = File.ReadAllBytes(path);
        if (content.Length > 16 * 1024 * 1024)
            throw new InvalidDataException("Legacy Agent source state is too large.");
        JsonSerializerOptions options = new(JsonSerializerDefaults.Web)
        {
            PropertyNameCaseInsensitive = false,
            UnmappedMemberHandling = JsonUnmappedMemberHandling.Skip
        };
        options.Converters.Add(new JsonStringEnumConverter(
            JsonNamingPolicy.CamelCase, allowIntegerValues: false));
        LegacyDocument document = JsonSerializer.Deserialize<LegacyDocument>(content, options)
            ?? throw new InvalidDataException("Legacy Agent source state is empty.");
        if (document.Sources is null)
            throw new InvalidDataException("Legacy Agent source state has no source list.");
        return document.Sources.Where(source => source.Lifecycle != StorageSourceLifecycle.Removed)
            .Select(StorageSourceValidation.NormalizeAndValidate).ToArray();
    }

    private sealed record LegacyDocument(List<StorageSource> Sources);
}
