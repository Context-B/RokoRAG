// SPDX-License-Identifier: GPL-3.0-only
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Routing;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Management;

public static class NativeTrustEndpoints
{
    public sealed record Enrollment([property: JsonPropertyName("authorization_id")] Guid AuthorizationId, string Secret,
        [property: JsonPropertyName("controller_id")] Guid ControllerId, string Csr);
    public sealed record Renewal([property: JsonPropertyName("controller_id")] Guid ControllerId,
        [property: JsonPropertyName("challenge_id")] string ChallengeId, string Signature);
    public static void MapNativeTrust(this IEndpointRouteBuilder app)
    {
        var group = app.MapGroup("/pairing/v3").RequireRateLimiting("pairing")
            .WithMetadata(new Microsoft.AspNetCore.Mvc.RequestSizeLimitAttribute(65536));
        group.AddEndpointFilter(async (context, next) => {
            context.HttpContext.Response.Headers.CacheControl = "no-store";
            try { return await next(context); }
            catch (AuditUnavailableException error)
            { return Results.Json(new { code = error.MayHaveChanged ? "AUDIT_OUTCOME_UNCONFIRMED" : "AUDIT_UNAVAILABLE", message = error.Message }, statusCode: 503); }
            catch (RegistrationException error) { return Results.Json(new { code = error.Code }, statusCode: error.StatusCode); }
            catch (Exception error) when (error is CryptographicException or FormatException or JsonException or ArgumentException)
            { return Results.BadRequest(new { code = "INVALID_REQUEST" }); }
            catch (IOException) { return Results.Json(new { code = "TRUST_STORAGE_UNAVAILABLE" }, statusCode: 503); }
        });
        group.MapGet("/root", (NativeTrustAuthority trust) => Results.Text(trust.RootPem, "application/x-pem-file"));
        group.MapGet("/version", (NativeTrustAuthority trust) => Results.Ok(new {
            agent = "rokorag-native-agent",
            protocol_version = NativeTrustAuthority.Protocol, instance_id = trust.InstanceId,
            release = typeof(NativeTrustAuthority).Assembly.GetName().Version?.ToString(3) }));
        group.MapPost("/enroll", (Enrollment request, NativeTrustAuthority trust) =>
            Results.Json(trust.Enroll(request.AuthorizationId, request.Secret, request.ControllerId, request.Csr), NativeTrustAuthority.Json));
        group.MapPost("/challenge/{controller:guid}", (Guid controller, NativeTrustAuthority trust) => Results.Ok(trust.CreateChallenge(controller)));
        group.MapPost("/renew", (Renewal request, NativeTrustAuthority trust) => Results.Json(
            trust.Renew(request.ControllerId, request.ChallengeId, request.Signature), NativeTrustAuthority.Json));
        group.MapGet("/status", (HttpContext context, NativeTrustAuthority trust) =>
            trust.Authenticate(context.Connection.ClientCertificate) is { Role: "application" } peer
                ? Results.Ok(new { controller_id = peer.ControllerId, active = true }) : Results.Unauthorized());
    }
}
