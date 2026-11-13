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
        context.CancellationToken.ThrowIfCancellationRequested();
        try
        {
            audit.RecordApplication(eventId, operationId, actor, request.Action, request.Outcome,
                request.Reason, request.Target.Length == 0 ? null : request.Target);
            return Task.FromResult(new SubmitAuditResponse { EventUuid = eventId.ToString("D") });
        }
        catch (AuditUnavailableException)
        { throw new RpcException(new Status(StatusCode.Unavailable, "Windows audit recording could not be confirmed.")); }
    }
}
