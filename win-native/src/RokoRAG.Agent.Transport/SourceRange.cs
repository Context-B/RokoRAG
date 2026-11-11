// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
namespace RokoRAG.Agent.Transport;

public sealed class SourceRangeException : Exception { }

public static class SourceRange
{
    public static (long Offset, long Length, bool Partial) Parse(string value, long size)
    {
        if (value.Length == 0) return (0, size, false);
        if (value.Length > 128 || !value.StartsWith("bytes=", StringComparison.Ordinal) || size == 0)
            throw new SourceRangeException();
        string[] parts = value[6..].Split('-');
        bool Number(string s, out long n) => long.TryParse(s, System.Globalization.NumberStyles.None,
            System.Globalization.CultureInfo.InvariantCulture, out n);
        if (parts.Length != 2) throw new SourceRangeException();
        if (parts[0].Length == 0)
        {
            if (!Number(parts[1], out long suffix) || suffix == 0) throw new SourceRangeException();
            long count = Math.Min(suffix, size);
            return (size - count, count, true);
        }
        if (!Number(parts[0], out long start) || start >= size) throw new SourceRangeException();
        long end = size - 1;
        if (parts[1].Length != 0 && (!Number(parts[1], out end) || end < start)) throw new SourceRangeException();
        return (start, Math.Min(end, size - 1) - start + 1, true);
    }
}
