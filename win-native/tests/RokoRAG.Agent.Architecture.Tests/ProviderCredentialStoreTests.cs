// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

using Google.Protobuf;
using Grpc.Core;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Transport;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class ProviderCredentialStoreTests
{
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

    private sealed class Context(string? identity = null) : ServerCallContext
    {
        protected override string MethodCore => "/rokorag.native.v1.ProviderCredential/Store";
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
