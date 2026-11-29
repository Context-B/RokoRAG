using System.Text.Json.Nodes;

namespace RokoRAG.Deploy;

// Version 1 belongs to Linux Swarm. The first Windows profile is version 2.
// Each subsequent breaking format change ships one conversion from the
// preceding version. Keep older steps so one installer can cross multiple versions.
internal static class WindowsProfileMigrations
{
    const int FirstWindowsVersion = 2;
    static readonly Action<JsonObject>[] Steps = [];

    internal static void Apply(JsonObject profile) => Apply(profile, Steps);

    internal static void Apply(JsonObject profile, IReadOnlyList<Action<JsonObject>> steps)
    {
        int version = (int?)profile["version"] ?? 0;
        int target = FirstWindowsVersion + steps.Count;
        if (version < FirstWindowsVersion || version > target)
            throw new InvalidDataException($"Cannot read Windows deployment profile version {version}. This Setup supports versions {FirstWindowsVersion} through {target}.");

        if (version == FirstWindowsVersion)
        {
            // Older profiles omitted these fields. Materialize their original
            // meaning before a later release changes a default or requires a value.
            if (profile["ingress"] is JsonObject ingress && !ingress.ContainsKey("port"))
                ingress["port"] = 443;
            if (profile["wsl_containers"] is JsonObject wsl && !wsl.ContainsKey("memory_mb"))
                wsl["memory_mb"] = 8192u;
        }
        while (version < target)
        {
            steps[version - FirstWindowsVersion](profile);
            profile["version"] = ++version;
        }
    }
}
