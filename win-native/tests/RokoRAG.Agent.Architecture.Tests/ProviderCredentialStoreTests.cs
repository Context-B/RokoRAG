// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Google.Protobuf;
using Grpc.Core;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Transport;
using RokoRAG.Native.V1;
using RokoRAG.Agent.Audit;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class ProviderCredentialStoreTests
{
    private static Context Authorized(string method)
    {
        var context = new Context(method: method);
        var http = new Microsoft.AspNetCore.Http.DefaultHttpContext();
        http.Items["rokorag.role"] = "application";
        http.Items[typeof(AuditActor)] = new AuditActor("controller", Guid.NewGuid().ToString());
        context.UserState["__HttpContext"] = http;
        return context;
    }

    // Audit failure prevents credential storage.
    [Fact]
    public async Task AuditFailurePreventsCredentialStorage()
    {
        var interceptor = new GatewayIdentityInterceptor(new(),
            Microsoft.Extensions.Logging.Abstractions.NullLogger<GatewayIdentityInterceptor>.Instance,
            new(new TestAudit { Fail = true }));
        bool called = false;
        var error = await Assert.ThrowsAsync<RpcException>(() => interceptor.UnaryServerHandler<StoreProviderCredentialRequest, ProviderCredentialStatus>(
            new() { CredentialId = Guid.NewGuid().ToString(), Secret = ByteString.CopyFromUtf8("do-not-record") },
            Authorized("/rokorag.native.v1.ProviderCredential/Store"),
            (_, _) => { called = true; return Task.FromResult(new ProviderCredentialStatus { Available = true }); }));
        Assert.False(called);
        Assert.Equal(StatusCode.Unavailable, error.StatusCode);
    }

    // Unconfirmed resolve outcome withholds secret.
    [Fact]
    public async Task UnconfirmedResolveOutcomeWithholdsSecret()
    {
        var sink = new TestAudit { FailAt = 1 };
        var interceptor = new GatewayIdentityInterceptor(new(),
            Microsoft.Extensions.Logging.Abstractions.NullLogger<GatewayIdentityInterceptor>.Instance, new(sink));
        var secret = new ProviderSecret { Secret = ByteString.CopyFromUtf8("do-not-record") };
        var error = await Assert.ThrowsAsync<RpcException>(() => interceptor.UnaryServerHandler<ProviderCredentialRequest, ProviderSecret>(
            new() { CredentialId = Guid.NewGuid().ToString(), Endpoint = "https://private-endpoint.example" },
            Authorized("/rokorag.native.v1.ProviderCredential/Resolve"), (_, _) => Task.FromResult(secret)));
        Assert.Equal(StatusCode.Unavailable, error.StatusCode);
        Assert.Empty(secret.Secret);
        var payload = System.Text.Json.JsonSerializer.Serialize(sink.Entries);
        Assert.DoesNotContain("do-not-record", payload);
        Assert.DoesNotContain("private-endpoint", payload);
        Assert.Equal("controller", sink.Entries.Single().Actor.Kind);
    }

    // Status success is quiet and unavailable status is audited.
    [Fact]
    public async Task StatusSuccessIsQuietAndUnavailableStatusIsAudited()
    {
        var sink = new TestAudit();
        var interceptor = new GatewayIdentityInterceptor(new(),
            Microsoft.Extensions.Logging.Abstractions.NullLogger<GatewayIdentityInterceptor>.Instance, new(sink));
        var context = Authorized("/rokorag.native.v1.ProviderCredential/Status");
        var request = new ProviderCredentialRequest { CredentialId = Guid.NewGuid().ToString() };
        await interceptor.UnaryServerHandler(request, context, (_, _) => Task.FromResult(new ProviderCredentialStatus { Available = true }));
        Assert.Empty(sink.Entries);
        await interceptor.UnaryServerHandler(request, context, (_, _) => Task.FromResult(new ProviderCredentialStatus { Available = false }));
        Assert.Equal(AuditAction.CredentialStatusFailure, sink.Entries.Single().Action);
    }

    // Gateway uses authenticated role not forwarded identity.
    [Theory]
    [InlineData(null, false)]
    [InlineData("console", false)]
    [InlineData("tunnel", false)]
    [InlineData("application", true)]
    public async Task Gateway_uses_authenticated_role_not_forwarded_identity(string? role, bool allowed)
    {
        var context = new Context("application");
        var http = new Microsoft.AspNetCore.Http.DefaultHttpContext();
        http.Request.Headers["x-rokorag-workload-id"] = "application";
        if (role is not null) http.Items["rokorag.role"] = role;
        context.UserState["__HttpContext"] = http;
        var interceptor = new GatewayIdentityInterceptor(new ApplicationAuthorizationPolicy(),
            Microsoft.Extensions.Logging.Abstractions.NullLogger<GatewayIdentityInterceptor>.Instance);
        bool reached = false;
        Task<string> Unary() => interceptor.UnaryServerHandler<string, string>("request", context,
            (_, _) => { reached = true; return Task.FromResult("response"); });
        Task Stream() => interceptor.ServerStreamingServerHandler<string, string>("request", null!, context,
            (_, _, _) => { reached = true; return Task.CompletedTask; });
        if (allowed)
        {
            Assert.Equal("response", await Unary());
            await Stream();
            Assert.True(reached);
        }
        else
        {
            Assert.Equal(StatusCode.PermissionDenied, (await Assert.ThrowsAsync<RpcException>(Unary)).StatusCode);
            Assert.Equal(StatusCode.PermissionDenied, (await Assert.ThrowsAsync<RpcException>(Stream)).StatusCode);
            Assert.False(reached);
        }
    }

    // Store writes only provider binding and clears temporary buffer.
    [Fact]
    public async Task Store_writes_only_provider_binding_and_clears_temporary_buffer()
    {
        Broker broker = new();
        ProviderCredentialGrpcService service = new(broker);
        Guid id = Guid.NewGuid();
        StoreProviderCredentialRequest request = new() { CredentialId = id.ToString(),
            Endpoint = "https://provider.test/v1", Secret = ByteString.CopyFromUtf8("fixture-key") };
        ProviderCredentialStatus result = await service.Store(request, new Context());
        Assert.True(result.Available);
        Assert.Empty(request.Secret);
        Assert.Equal(ProviderCredentials.Request(id, request.Endpoint), broker.Binding);
        Assert.Equal("fixture-key", System.Text.Encoding.UTF8.GetString(broker.Stored));
        Assert.All(broker.Submitted.ToArray(), value => Assert.Equal((byte)0, value));
        Assert.DoesNotContain("fixture-key", result.ToString());
    }

    // Invalid key size is rejected before storage.
    [Theory]
    [InlineData(0)]
    [InlineData(2561)]
    public async Task Invalid_key_size_is_rejected_before_storage(int size)
    {
        Broker broker = new();
        ProviderCredentialGrpcService service = new(broker);
        RpcException error = await Assert.ThrowsAsync<RpcException>(() => service.Store(new() {
            CredentialId = Guid.NewGuid().ToString(), Endpoint = "https://provider.test/v1",
            Secret = ByteString.CopyFrom(new byte[size]) }, new Context()));
        Assert.Equal(StatusCode.InvalidArgument, error.StatusCode);
        Assert.Null(broker.Binding);
    }

    // Storage failure is sanitized and buffer is cleared.
    [Fact]
    public async Task Storage_failure_is_sanitized_and_buffer_is_cleared()
    {
        Broker broker = new() { Fail = true };
        ProviderCredentialGrpcService service = new(broker);
        RpcException error = await Assert.ThrowsAsync<RpcException>(() => service.Store(new() {
            CredentialId = Guid.NewGuid().ToString(), Endpoint = "https://provider.test/v1",
            Secret = ByteString.CopyFromUtf8("fixture-key") }, new Context()));
        Assert.DoesNotContain("fixture-key", error.ToString());
        Assert.All(broker.Submitted.ToArray(), value => Assert.Equal((byte)0, value));
    }

    private sealed class Broker : IWritableCredentialBroker
    {
        public CredentialRequest? Binding;
        public ReadOnlyMemory<byte> Submitted;
        public byte[] Stored = [];
        public bool Fail;
        public ValueTask StoreAsync(CredentialRequest request, string username,
            ReadOnlyMemory<byte> secret, CancellationToken cancellationToken)
        {
            Binding = request; Submitted = secret;
            if (Fail) throw new CredentialUnavailableException("fixture-key must not escape");
            Stored = secret.ToArray();
            return ValueTask.CompletedTask;
        }
        public ValueTask<ICredentialLease> AcquireAsync(CredentialRequest request, CancellationToken cancellationToken) =>
            throw new InvalidOperationException("Store must not resolve the key again.");
    }

    private sealed class Context(string? identity = null, string method = "/rokorag.native.v1.ProviderCredential/Store") : ServerCallContext
    {
        protected override string MethodCore => method;
        protected override string HostCore => "localhost";
        protected override string PeerCore => "fixture";
        protected override DateTime DeadlineCore => DateTime.MaxValue;
        protected override Metadata RequestHeadersCore => identity is null ? new() : new() { { "x-rokorag-workload-id", identity } };
        protected override CancellationToken CancellationTokenCore => CancellationToken.None;
        protected override Metadata ResponseTrailersCore => new();
        protected override Status StatusCore { get; set; }
        protected override WriteOptions? WriteOptionsCore { get; set; }
        protected override AuthContext AuthContextCore => null!;
        protected override ContextPropagationToken CreatePropagationTokenCore(ContextPropagationOptions? options) =>
            throw new NotSupportedException();
        protected override Task WriteResponseHeadersAsyncCore(Metadata responseHeaders) => Task.CompletedTask;
    }
}
