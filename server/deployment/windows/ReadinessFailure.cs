using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace RokoRAG.Deploy;

// This snapshot crosses the session shutdown boundary and can be shared with
// support. Never include raw log lines, inspect configuration, or environment.
internal sealed record ReadinessEvidence(string Container, string Reason, long ElapsedSeconds,
    string? ContainerState, int? ExitCode, bool? OOMKilled, string? Health, int? ProbeExitCode,
    string? ProbeOutput, string? LogExcerpt, uint RequestedMemoryMiB, uint? RequestedCpus,
    long? GuestMemoryKiB, int? GuestCpus, string? CollectionError, string? ProbeFinishedAt = null);

internal sealed class ReadinessFailure(ReadinessEvidence evidence, Exception cause)
    : Exception($"{evidence.Container}: {evidence.Reason}", cause)
{
    internal ReadinessEvidence Evidence => evidence;

    // Retain recognizable diagnostics verbatim while discarding all variable
    // text (URLs, credentials, filenames, request bodies and model inputs).
    static string? Excerpt(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return null;
        const string vocabulary = @"\b(?:out of memory|cannot allocate memory|killed process|connection refused|connection reset by peer|timed out|no space left on device|permission denied|no such file or directory|illegal instruction|segmentation fault|address already in use|temporary failure in name resolution|application startup failed|application startup complete|MemoryError|ModuleNotFoundError|ImportError|RuntimeError|ValueError|ConnectionRefusedError|TimeoutError|URLError|FileNotFoundError|OSError)\b";
        var matches = Regex.Matches(raw, vocabulary, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)
            .Select(m => m.Value).Distinct(StringComparer.OrdinalIgnoreCase).Take(12).ToArray();
        return matches.Length == 0 ? "[output redacted]" : string.Join(" … ", matches);
    }

    internal static ReadinessFailure Capture(DeploymentProfile profile, Commands commands, string name,
        string reason, TimeSpan elapsed, JsonNode? state, Exception cause)
    {
        var errors = new List<string>();
        string? Read(string label, params string[] args)
        {
            try { if (commands.Diagnostic(args) is string value) return value; }
            catch (Exception) { /* Keep the original readiness failure. */ }
            errors.Add(label);
            return null;
        }
        var logs = Read("container logs", "logs", "--tail", "32", name);
        var guest = Read("WSL capacity", "system", "session", "run", "/bin/sh", "-c",
            "awk '/^MemTotal:/ {print $2}' /proc/meminfo; getconf _NPROCESSORS_ONLN || nproc")?
            .Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        var probe = (state?["Health"]?["Log"] as JsonArray)?.LastOrDefault();
        return new(new(name, reason, (long)elapsed.TotalSeconds, (string?)state?["Status"],
            (int?)state?["ExitCode"], (bool?)state?["OOMKilled"], (string?)state?["Health"]?["Status"],
            (int?)probe?["ExitCode"], Excerpt((string?)probe?["Output"]), Excerpt(logs), profile.Memory,
            profile.Cpus, long.TryParse(guest?.ElementAtOrDefault(0), out var memory) ? memory : null,
            int.TryParse(guest?.ElementAtOrDefault(1), out var cpus) ? cpus : null,
            errors.Count == 0 ? null : string.Join(", ", errors) + " unavailable", (string?)probe?["End"]), cause);
    }
}
