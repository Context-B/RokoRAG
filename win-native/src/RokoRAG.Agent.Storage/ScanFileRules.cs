// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using System.Text;
using System.Text.RegularExpressions;

namespace RokoRAG.Agent.Storage;

/// <summary>File globs match a basename, root-relative path, or canonical virtual path.</summary>
public sealed class ScanFileRules
{
    private readonly string root;
    private readonly string virtualRoot;
    private readonly string[] includes;
    private readonly string[] excludes;
    private readonly Regex[] includeMatchers;
    private readonly Regex[] excludeMatchers;

    public ScanFileRules(Guid sourceId, string root, IReadOnlyList<string> includes, IReadOnlyList<string> excludes)
    {
        this.root = root;
        virtualRoot = "/data/rokorag/sources/native/" + sourceId.ToString("D") + (root == "." ? "" : "/" + root);
        this.includes = includes.Count == 0 ? ["*"] : includes.ToArray();
        this.excludes = excludes.ToArray();
        includeMatchers = this.includes.Select(Compile).ToArray();
        excludeMatchers = this.excludes.Select(Compile).ToArray();
        SearchPatterns = this.includes.Select(SearchPattern).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        if (SearchPatterns.Contains("*")) SearchPatterns = ["*"];
    }

    public string[] SearchPatterns { get; }

    private string Relative(string path) => root == "." ? path : path[(root.Length + 1)..];

    public bool IncludesFile(string path)
    {
        string name = path.Split('/')[^1];
        if (name.Equals(".vfi-root", StringComparison.OrdinalIgnoreCase)) return false;
        string relative = Relative(path);
        string[] candidates = [name, relative, virtualRoot + "/" + relative];
        return !excludeMatchers.Any(rule => candidates.Any(rule.IsMatch))
            && includeMatchers.Any(rule => candidates.Any(rule.IsMatch));
    }

    public bool CanVisitDirectory(string path)
    {
        string relative = Relative(path) + "/";
        string absolute = virtualRoot + "/" + relative;
        // A trailing star can consume every descendant after this prefix.
        // A matching directory basename alone does not exclude its contents.
        for (int i = 0; i < excludes.Length; i++)
            if (excludes[i].EndsWith('*') &&
                (excludeMatchers[i].IsMatch(relative) || excludeMatchers[i].IsMatch(absolute))) return false;
        foreach (string pattern in includes)
        {
            if (!pattern.Contains('/')) return true;
            int wildcard = pattern.IndexOfAny(['*', '?', '[']);
            string prefix = wildcard < 0 ? pattern : pattern[..wildcard];
            if (Compatible(relative, prefix) || Compatible(absolute, prefix)) return true;
        }
        return false;
    }

    private static bool Compatible(string directory, string prefix) =>
        directory.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
        || prefix.StartsWith(directory, StringComparison.OrdinalIgnoreCase);

    private static string SearchPattern(string pattern)
    {
        if (pattern.Length == 0 || pattern.Contains('\\')) return "*";
        // Use a safe filename superset for directory enumeration, then enforce
        // the complete path glob before opening a file. Stars in existing rules
        // can span separators, so blindly taking the final pattern segment is unsafe.
        int wildcard = pattern.LastIndexOfAny(['*', '?', '[', ']']);
        string suffix = pattern[(wildcard + 1)..];
        int separator = suffix.LastIndexOf('/');
        if (separator >= 0) return suffix[(separator + 1)..] is { Length: > 0 } name ? name : "*";
        return wildcard < 0 ? pattern : "*" + suffix;
    }

    private static Regex Compile(string pattern)
    {
        var expression = new StringBuilder("\\A");
        for (int i = 0; i < pattern.Length; i++)
        {
            char c = pattern[i];
            if (c == '*') expression.Append(".*");
            else if (c == '?') expression.Append('.');
            else if (c == '[')
            {
                int start = i + 1, end = start;
                if (end < pattern.Length && pattern[end] == '!') end++;
                if (end < pattern.Length && pattern[end] == ']') end++;
                while (end < pattern.Length && pattern[end] != ']') end++;
                if (end == pattern.Length) { expression.Append("\\["); continue; }
                string contents = pattern[start..end];
                bool negate = contents.StartsWith('!');
                if (negate) contents = contents[1..];
                expression.Append('[');
                if (negate) expression.Append('^');
                foreach (char member in contents)
                {
                    if (member is '\\' or ']' or '^' or '[') expression.Append('\\');
                    expression.Append(member);
                }
                expression.Append(']');
                i = end;
            }
            else expression.Append(Regex.Escape(c.ToString()));
        }
        expression.Append("\\z");
        return new Regex(expression.ToString(), RegexOptions.IgnoreCase | RegexOptions.CultureInvariant
            | RegexOptions.Singleline | RegexOptions.NonBacktracking);
    }
}
