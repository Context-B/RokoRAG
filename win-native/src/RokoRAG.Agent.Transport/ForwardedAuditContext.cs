using System.Text.Json;
using RokoRAG.Agent.Audit;
using Grpc.Core;

namespace RokoRAG.Agent.Transport;

internal static class ForwardedAuditContext
{
    public static AuditUser? Read(ServerCallContext context)
    {
        var values = context.RequestHeaders.Where(x => x.Key == "rokorag-audit-context-bin").ToArray();
        if (values.Length == 0) return null;
        if (values.Length != 1 || values[0].ValueBytes.Length > 4096) throw Invalid();
        try
        {
            var value = JsonSerializer.Deserialize<AuditUser>(values[0].ValueBytes,
                new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower });
            if (value is null || value.Kind is not ("user" or "system" or "unknown") ||
                !Guid.TryParseExact(value.OperationId, "D", out var op) || op == Guid.Empty ||
                new[] { value.Issuer, value.Subject, value.Username }.Any(v => v is null || v.Length > 512 || v.Any(char.IsControl)) ||
                (value.Kind == "user" && (string.IsNullOrEmpty(value.Issuer) || string.IsNullOrEmpty(value.Subject) ||
                    !Guid.TryParseExact(value.SessionId, "D", out var session) || session == Guid.Empty))) throw Invalid();
            return value;
        }
        catch (JsonException) { throw Invalid(); }
    }
    private static RpcException Invalid() => new(new Status(StatusCode.InvalidArgument, "Invalid audit attribution context."));
}
