using Grpc.Core;
using RokoRAG.Agent.Audit;
using RokoRAG.Native.V1;
using System.Text.RegularExpressions;

namespace RokoRAG.Agent.Transport;

public sealed class AuditGrpcService(AuditTrail audit) : RokoRAG.Native.V1.Audit.AuditBase
{
    private static bool Code(string value) => value.Length is > 0 and <= 64 &&
        Regex.IsMatch(value, "\\A[A-Za-z][A-Za-z0-9_.-]*\\z");

    public override Task<SubmitAuditResponse> Submit(SubmitAuditRequest request, ServerCallContext context)
    {
        if (!Guid.TryParseExact(request.EventUuid, "D", out var eventId) || eventId == Guid.Empty ||
            !Guid.TryParseExact(request.OperationUuid, "D", out var operationId) || operationId == Guid.Empty ||
            !Code(request.Action) || !Code(request.Reason) ||
            request.Outcome is not ("attempt" or "succeeded" or "failed" or "denied" or "observed") ||
            request.Target.Length > 128 || (request.Target.Length > 0 &&
                !Regex.IsMatch(request.Target, "\\A[A-Za-z0-9][A-Za-z0-9_.:/-]*\\z")))
            throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid audit identifiers, codes, outcome, or target."));
        var actor = context.GetHttpContext().Items[typeof(AuditActor)] as AuditActor;
        if (actor is not { Kind: "controller", Id: not null })
            throw new RpcException(new Status(StatusCode.Unauthenticated, "Authenticated controller required."));
        if (actor.User is { } user && user.OperationId != operationId.ToString("D"))
            throw new RpcException(new Status(StatusCode.InvalidArgument, "Audit operation does not match its identity context."));
        RokoRAG.Agent.Audit.KeycloakAuditSource? source = null;
        if (request.Keycloak is { } k)
        {
            if (request.Action is not ("keycloak.user" or "keycloak.admin") ||
                request.Outcome is not ("succeeded" or "failed") ||
                !Guid.TryParseExact(k.EventId, "D", out var sourceId) || sourceId == Guid.Empty ||
                k.OccurredUnixMs <= 0 || k.OccurredUnixMs > DateTimeOffset.UtcNow.AddMinutes(5).ToUnixTimeMilliseconds() ||
                k.RealmName is not ("master" or "rokorag") || !Code(k.EventType) ||
                k.ResourceAction is not ("" or "reset-password" or "logout" or "execute-actions-email" or "send-verify-email" or "impersonation") ||
                string.IsNullOrEmpty(k.RealmId) ||
                new[] { k.RealmId, k.ActorUserId, k.ActorRealmId, k.ClientId, k.ResourceType, k.ResourceId, k.ActorDisplayName }
                    .Any(v => v.Length > 256 || v.Any(char.IsControl)))
                throw new RpcException(new Status(StatusCode.InvalidArgument, "Invalid Keycloak audit source."));
            source = new(k.EventId, DateTimeOffset.FromUnixTimeMilliseconds(k.OccurredUnixMs), k.RealmId,
                k.RealmName, k.EventType, k.ActorUserId, k.ActorRealmId, k.ClientId,
                k.ResourceType, k.ResourceId, k.ActorDisplayName, k.ResourceAction);
        }
        else if (request.Action is "keycloak.user" or "keycloak.admin")
            throw new RpcException(new Status(StatusCode.InvalidArgument, "Keycloak source metadata required."));
        context.CancellationToken.ThrowIfCancellationRequested();
        try
        {
            audit.RecordApplication(eventId, operationId, actor, request.Action, request.Outcome,
                request.Reason, request.Target.Length == 0 ? null : request.Target, source);
            return Task.FromResult(new SubmitAuditResponse { EventUuid = eventId.ToString("D"), SourceEventId = source?.EventId ?? "" });
        }
        catch (AuditUnavailableException)
        { throw new RpcException(new Status(StatusCode.Unavailable, "Windows audit recording could not be confirmed.")); }
    }
}
