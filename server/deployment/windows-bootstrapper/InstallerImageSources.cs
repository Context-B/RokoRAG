using System;
using System.Collections.Generic;
using Microsoft.Win32;

namespace RokoRAG.Bootstrap;

// Burn can inherit an old environment from Explorer or an open terminal. Save
// only registry locations so the wizard can resume under a different process.
internal static class InstallerImageSources
{
    static readonly string[] Names = { "ROKORAG_IMAGE_REPOSITORY", "ROKORAG_DOCKERHUB_REGISTRY",
                                       "ROKORAG_GHCR_REGISTRY", "ROKORAG_QUAY_REGISTRY" };

    static string Persisted(string name, Func<string, EnvironmentVariableTarget, string?> read) =>
        read(name, EnvironmentVariableTarget.User) ?? read(name, EnvironmentVariableTarget.Machine) ?? "";

    internal static void Capture(RegistryKey sources, Func<string, EnvironmentVariableTarget, string?> read)
    {
        foreach (string name in Names)
        {
            // Remember the baseline separately so Retry can distinguish a user
            // correction from an intentional shell override that survived a reboot.
            string persisted = Persisted(name, read);
            sources.SetValue("Initial." + name, persisted);
            sources.SetValue(name, read(name, EnvironmentVariableTarget.Process) ?? persisted);
        }
    }

    internal static Dictionary<string, string> ForAttempt(RegistryKey? sources,
        Func<string, EnvironmentVariableTarget, string?> read)
    {
        var result = new Dictionary<string, string>();
        foreach (string name in Names)
        {
            string persisted = Persisted(name, read);
            string? initial = sources?.GetValue("Initial." + name) as string;
            string captured = sources?.GetValue(name) as string ?? "";
            // The open wizard still has the old process environment. A changed
            // Windows setting, including removal, takes effect on the next attempt.
            if (initial != null && persisted != initial)
                result[name] = persisted;
            else
                result[name] = read(name, EnvironmentVariableTarget.Process)
                    ?? (captured.Length == 0 ? persisted : captured);
        }
        return result;
    }
}
