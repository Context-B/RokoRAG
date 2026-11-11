// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

namespace RokoRAG.Agent.Host;

public sealed class PortBoundaryMiddleware(
    RequestDelegate next,
    AgentEndpointOptions endpoints)
{
    public async Task InvokeAsync(HttpContext context)
    {
        bool isManagement = context.Request.Path.StartsWithSegments("/management");
        bool isController = context.Request.Path.StartsWithSegments("/controller");
        bool isPairing = context.Request.Path.StartsWithSegments("/pairing");
        bool isGrpc = context.Request.ContentType?.StartsWith(
            "application/grpc",
            StringComparison.OrdinalIgnoreCase) == true;

        if (((isPairing || isController) && context.Connection.LocalPort != endpoints.RegistrationPort) ||
            (!isPairing && !isController && context.Connection.LocalPort == endpoints.RegistrationPort) ||
            (isManagement && context.Connection.LocalPort != endpoints.ManagementPort) ||
            (isGrpc && context.Connection.LocalPort != endpoints.GrpcPort) ||
            (!isManagement && !isGrpc && !isPairing && !isController))
        {
            context.Response.StatusCode = StatusCodes.Status404NotFound;
            return;
        }

        await next(context);
    }
}
