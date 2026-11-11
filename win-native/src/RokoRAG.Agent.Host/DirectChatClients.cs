using System.Net;
using System.Text.Json;

namespace RokoRAG.Agent.Host;

public sealed record DirectChatClient(string Id, string Name, bool Enabled, string Generation, string[] RedirectUris,
    string EntraClientId = "", bool AllowVariableLoopbackPort = false);

public static class DirectChatClients
{
    public static DirectChatClient[] Parse(string json)
    {
        if (json.Length > 24000) throw new ArgumentException("Too many direct clients.");
        var clients = JsonSerializer.Deserialize<DirectChatClient[]>(json, new JsonSerializerOptions(JsonSerializerDefaults.Web))
            ?? throw new ArgumentException("Invalid direct clients.");
        if (clients.Length > 32 || clients.Any(c => c is null) || clients.Select(c => c.Id).Distinct().Count() != clients.Length)
            throw new ArgumentException("Invalid direct clients.");
        foreach (var c in clients)
            if (!Guid.TryParseExact(c.Id, "N", out _) || !Guid.TryParseExact(c.Generation, "N", out _) ||
                string.IsNullOrWhiteSpace(c.Name) || c.Name.Length > 100 || c.RedirectUris is null ||
                c.RedirectUris.Length is < 1 or > 8 || c.RedirectUris.Any(r => !ValidRedirect(r)) ||
                (!string.IsNullOrEmpty(c.EntraClientId) && !Guid.TryParse(c.EntraClientId, out _)))
                throw new ArgumentException("Invalid approved client or callback address.");
        return clients;
    }

    public static bool ValidRedirect(string? value) => value is { Length: <= 2048 } &&
        !value.Any(char.IsWhiteSpace) && Uri.TryCreate(value, UriKind.Absolute, out var uri) &&
        uri.UserInfo.Length == 0 && uri.Fragment.Length == 0 && uri.Query.Length == 0 && uri.Host.Length > 0 &&
        (uri.Scheme == "https" || uri.Scheme == "http" && IPAddress.TryParse(uri.Host.Trim('[', ']'), out var ip) && IPAddress.IsLoopback(ip));

    public static bool Matches(string approved, string? actual, bool allowVariableLoopbackPort = false)
    {
        if (!ValidRedirect(actual)) return false;
        if (string.Equals(approved, actual, StringComparison.Ordinal)) return true;
        if (!allowVariableLoopbackPort) return false;
        var a = new Uri(approved); var b = new Uri(actual!);
        return IPAddress.TryParse(a.Host.Trim('[', ']'), out var ip) && IPAddress.IsLoopback(ip) &&
            a.Scheme == b.Scheme && a.Host == b.Host && a.AbsolutePath == b.AbsolutePath && a.Query == b.Query;
    }

    public static string Prefix(DirectChatClient client) => "rokorag-direct-" + client.Id + "-" + client.Generation + "-";
}
