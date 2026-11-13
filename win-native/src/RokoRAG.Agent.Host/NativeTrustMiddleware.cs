using RokoRAG.Agent.Management;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Host;

/// <summary>Recheck identity per request and terminate expired/revoked streams.</summary>
public sealed class NativeTrustMiddleware(RequestDelegate next, NativeTrustAuthority trust,
    AgentEndpointOptions endpoints, TimeProvider clock)
{
    public async Task InvokeAsync(HttpContext context)
    {
        bool protectedRequest = context.Connection.LocalPort == endpoints.GrpcPort ||
            context.Request.Path.StartsWithSegments("/controller") ||
            context.Request.Path == "/pairing/v3/status";
        if (!protectedRequest)
        {
            using var anonymous = trust.Audit.As(AuditActor.Unauthenticated);
            await next(context); return;
        }
        var certificate = await context.Connection.GetClientCertificateAsync();
        var peer = trust.Authenticate(certificate);
        if (peer is null) { trust.Audit.Denied(AuditAction.AuthenticationDenied); context.Response.StatusCode = 403; return; }
        var notAfter = new DateTimeOffset(certificate!.NotAfter.ToUniversalTime());
        if (notAfter <= clock.GetUtcNow()) { trust.Audit.Denied(AuditAction.AuthenticationDenied); context.Response.StatusCode = 403; return; }
        context.Items[typeof(NativeTrustAuthority.Peer)] = peer;
        context.Items["rokorag.role"] = peer.Role;
        var auditActor = new AuditActor("controller", peer.ControllerId.ToString("D"), peer.Issuer + ":" + peer.Serial);
        context.Items[typeof(AuditActor)] = auditActor;
        using var actor = trust.Audit.As(auditActor);
        using var revocation = trust.Lifetime(peer).Register(context.Abort);
        using var stop = CancellationTokenSource.CreateLinkedTokenSource(context.RequestAborted);
        Task expiry = CertificateExpiry.WatchAsync(notAfter, context.Abort, clock, stop.Token);
        try { await next(context); }
        finally
        {
            await stop.CancelAsync();
            await expiry;
        }
    }
}
