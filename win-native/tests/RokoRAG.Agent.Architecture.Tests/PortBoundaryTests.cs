// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Microsoft.AspNetCore.Http;
using RokoRAG.Agent.Host;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class PortBoundaryTests
{
    // Pairing listener is isolated from management and workload routes.
    [Theory]
    [InlineData("/controller/v1/gateway-trust", 7446, "application/json", true)]
    [InlineData("/controller/v1/gateway-trust", 7443, "application/json", false)]
    [InlineData("/controller/v1/gateway-trust", 7444, "application/json", false)]
    [InlineData("/controller/v1/storage-sources", 7446, "application/json", true)]
    [InlineData("/controller/v1/storage-sources", 7443, "application/json", false)]
    [InlineData("/controller/v1/storage-sources", 7444, "application/json", false)]
    [InlineData("/pairing/v3/enroll", 7446, "application/json", true)]
    [InlineData("/pairing/v3/enroll", 7443, "application/json", false)]
    [InlineData("/pairing/v3/enroll", 7444, "application/grpc", false)]
    [InlineData("/management/deployment/capabilities", 7446, "application/json", false)]
    [InlineData("/management/deployment/capabilities", 7443, "application/json", true)]
    [InlineData("/rokorag.native.v1.AgentControl/Call", 7446, "application/grpc", false)]
    [InlineData("/rokorag.native.v1.AgentControl/Call", 7444, "application/grpc", true)]
    public async Task Pairing_listener_is_isolated_from_management_and_workload_routes(string path, int port, string contentType, bool allowed)
    {
        bool reached = false;
        PortBoundaryMiddleware middleware = new(_ => { reached = true; return Task.CompletedTask; }, new AgentEndpointOptions());
        DefaultHttpContext context = new();
        context.Request.Path = path;
        context.Request.ContentType = contentType;
        context.Connection.LocalPort = port;
        await middleware.InvokeAsync(context);
        Assert.Equal(allowed, reached);
        if (!allowed) Assert.Equal(404, context.Response.StatusCode);
    }
}
