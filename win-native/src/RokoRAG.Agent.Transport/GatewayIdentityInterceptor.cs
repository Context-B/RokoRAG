// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Grpc.Core;
using Grpc.Core.Interceptors;
using Microsoft.Extensions.Logging;

namespace RokoRAG.Agent.Transport;

public sealed class GatewayIdentityInterceptor(
    ApplicationAuthorizationPolicy authorizationPolicy,
    ILogger<GatewayIdentityInterceptor> logger) : Interceptor
{
    public override Task<TResponse> UnaryServerHandler<TRequest, TResponse>(
        TRequest request,
        ServerCallContext context,
        UnaryServerMethod<TRequest, TResponse> continuation)
    {
        string? role = context.GetHttpContext().Items["rokorag.role"] as string;

        if (string.IsNullOrWhiteSpace(role) ||
            !authorizationPolicy.IsAllowed(role, context.Method))
        {
            logger.LogWarning(
                "Denied Native Agent RPC {Method} for application role {Role}",
                context.Method,
                role ?? "missing");
            throw new RpcException(new Status(
                StatusCode.PermissionDenied,
                "The authenticated application is not authorized for this operation."));
        }

        return continuation(request, context);
    }
    public override Task ServerStreamingServerHandler<TRequest, TResponse>(TRequest request,
        IServerStreamWriter<TResponse> responseStream, ServerCallContext context,
        ServerStreamingServerMethod<TRequest, TResponse> continuation)
    {
        string? role = context.GetHttpContext().Items["rokorag.role"] as string;
        if (role is null || !authorizationPolicy.IsAllowed(role, context.Method))
            throw new RpcException(new Status(StatusCode.PermissionDenied, "Application is not authorized."));
        return continuation(request, responseStream, context);
    }
}
