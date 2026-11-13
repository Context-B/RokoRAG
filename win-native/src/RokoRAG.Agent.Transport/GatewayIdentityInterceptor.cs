// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Grpc.Core;
using Grpc.Core.Interceptors;
using Microsoft.Extensions.Logging;
using RokoRAG.Agent.Audit;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Transport;

public sealed class GatewayIdentityInterceptor(
    ApplicationAuthorizationPolicy authorizationPolicy,
    ILogger<GatewayIdentityInterceptor> logger, AuditTrail? audit = null) : Interceptor
{
    private readonly AuditTrail audit = audit ?? AuditTrail.Unavailable();
    public override async Task<TResponse> UnaryServerHandler<TRequest, TResponse>(
        TRequest request,
        ServerCallContext context,
        UnaryServerMethod<TRequest, TResponse> continuation)
    {
        string? role = context.GetHttpContext().Items["rokorag.role"] as string;
        var verifiedActor = context.GetHttpContext().Items[typeof(AuditActor)] as AuditActor ?? AuditActor.Unauthenticated;
        using var actor = audit.As(verifiedActor);

        if (string.IsNullOrWhiteSpace(role) ||
            !authorizationPolicy.IsAllowed(role, context.Method))
        {
            audit.Denied(AuditAction.AuthorizationDenied);
            logger.LogWarning(
                "Denied Native Agent RPC {Method} for application role {Role}",
                context.Method,
                role ?? "missing");
            throw new RpcException(new Status(
                StatusCode.PermissionDenied,
                "The authenticated application is not authorized for this operation."));
        }

        var user = ForwardedAuditContext.Read(context);
        verifiedActor = verifiedActor with { User = user };
        context.GetHttpContext().Items[typeof(AuditActor)] = verifiedActor;
        using var attributed = audit.As(verifiedActor);
        (AuditAction? action, string? target, bool mutation) = Describe(request, context.Method);
        if (action is null) return await continuation(request, context);
        bool status = context.Method.EndsWith("/Status", StringComparison.Ordinal);
        try
        {
            if (status)
            {
                TResponse result;
                try { result = await continuation(request, context); }
                catch
                {
                    if (!audit.TryRecord(action.Value, target, "failed", "STATUS_FAILED")) throw new AuditUnavailableException();
                    throw;
                }
                if ((result is EncryptionKeyStatus { Available: false } or ProviderCredentialStatus { Available: false }) &&
                    !audit.TryRecord(action.Value, target, "failed", "CREDENTIAL_UNAVAILABLE"))
                    throw new AuditUnavailableException();
                return result;
            }
            using var operation = audit.Begin(action.Value, target, mutation);
            TResponse response = await continuation(request, context);
            try { operation.Complete(); }
            catch
            {
                if (response is EncryptionKeySecret encryption) encryption.Secret = Google.Protobuf.ByteString.Empty;
                if (response is ProviderSecret provider) provider.Secret = Google.Protobuf.ByteString.Empty;
                throw;
            }
            return response;
        }
        catch (AuditUnavailableException error)
        { throw new RpcException(new Status(StatusCode.Unavailable, error.Message)); }
    }

    private static (AuditAction?, string?, bool) Describe<T>(T request, string method)
    {
        string? id = request switch {
            StoreEncryptionKeyRequest value => value.InstallationId,
            EncryptionKeyRequest value => value.InstallationId,
            StoreProviderCredentialRequest value => value.CredentialId,
            ProviderCredentialRequest value => value.CredentialId,
            _ => null };
        if (id is null) return (null, null, false);
        string target = Guid.TryParse(id, out var parsed) ? parsed.ToString("D") : "invalid-identifier";
        if (request is EncryptionKeyRequest key) target += ":" + Purpose(key.Purpose);
        if (request is StoreEncryptionKeyRequest store) target += ":" + Purpose(store.Purpose);
        bool encryption = request is EncryptionKeyRequest or StoreEncryptionKeyRequest;
        return method.Split('/').Last() switch {
            "Store" or "StoreOnce" => (encryption ? AuditAction.KeyStore : AuditAction.CredentialStore, target, true),
            "Resolve" => (encryption ? AuditAction.KeyResolve : AuditAction.CredentialResolve, target, false),
            "Status" => (encryption ? AuditAction.KeyStatusFailure : AuditAction.CredentialStatusFailure, target, false),
            _ => (null, null, false) };
    }
    private static string Purpose(EncryptionKeyPurpose value) => value switch {
        EncryptionKeyPurpose.DatabaseTdeKeyring => "database-tde-keyring",
        EncryptionKeyPurpose.BackupRepositoryPassphrase => "backup-repository-passphrase", _ => "invalid-purpose" };
    public override async Task ServerStreamingServerHandler<TRequest, TResponse>(TRequest request,
        IServerStreamWriter<TResponse> responseStream, ServerCallContext context,
        ServerStreamingServerMethod<TRequest, TResponse> continuation)
    {
        string? role = context.GetHttpContext().Items["rokorag.role"] as string;
        if (role is null || !authorizationPolicy.IsAllowed(role, context.Method))
        {
            using var actor = audit.As(context.GetHttpContext().Items[typeof(AuditActor)] as AuditActor ?? AuditActor.Unauthenticated);
            audit.Denied(AuditAction.AuthorizationDenied);
            throw new RpcException(new Status(StatusCode.PermissionDenied, "Application is not authorized."));
        }
        var verified = context.GetHttpContext().Items[typeof(AuditActor)] as AuditActor ?? AuditActor.Unauthenticated;
        verified = verified with { User = ForwardedAuditContext.Read(context) };
        context.GetHttpContext().Items[typeof(AuditActor)] = verified;
        using var attributed = audit.As(verified);
        await continuation(request, responseStream, context);
    }
}
