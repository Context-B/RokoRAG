using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;

namespace RokoRAG.Setup;

// Burn runs before the desktop runtime is installed. Both UIs can read these
// existing profile and status fields using the Windows framework serializer.
internal static class ConsoleLink
{
    [DataContract] sealed class Profile { [DataMember(Name = "ingress")] public Ingress? Address { get; set; } }
    [DataContract] sealed class Ingress
    {
        [DataMember(Name = "hostname")] public string? Host { get; set; }
        [DataMember(Name = "port")] public int? Port { get; set; }
    }
    [DataContract] sealed class Status { [DataMember] public string? Stage { get; set; } }

    static T? Read<T>(string name) where T : class
    {
        using var stream = new FileStream(Path.Combine(MaintenanceStop.Root, name), FileMode.Open, FileAccess.Read,
            FileShare.Read | FileShare.Delete);
        return new DataContractJsonSerializer(typeof(T)).ReadObject(stream) as T;
    }

    internal static Uri? ReadyAddress()
    {
        try
        {
            if (!MaintenanceStop.Running() || MaintenanceStop.Pending ||
                File.Exists(Path.Combine(MaintenanceStop.Root, "update.json")) || Read<Status>("status.json")?.Stage != "ready")
                return null;
            var address = Read<Profile>("deployment.json")?.Address;
            if (address?.Host is not string host || Uri.CheckHostName(host) is not (UriHostNameType.Dns or UriHostNameType.IPv4))
                return null;
            int port = address.Port ?? 443;
            return port is > 0 and <= 65535 ? new UriBuilder("https", host, port).Uri : null;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or SerializationException or UriFormatException)
        {
            // Opening Setup must also work while an installation is incomplete.
            return null;
        }
    }

    internal static string? Open(Uri displayed)
    {
        var current = ReadyAddress();
        if (current == null) return "The Console is no longer running.";
        if (current != displayed) return "The Console address has changed. Reopen Setup to see the current address.";
        try
        {
            using var browser = Process.Start(new ProcessStartInfo(displayed.AbsoluteUri) { UseShellExecute = true });
            return null;
        }
        catch (Win32Exception error) { return $"Windows could not open the Console. {error.Message}"; }
    }
}
