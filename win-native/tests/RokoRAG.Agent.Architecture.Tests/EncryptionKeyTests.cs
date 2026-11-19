// SPDX-License-Identifier: GPL-3.0-only
using System.ComponentModel;
using Google.Protobuf;
using Grpc.Core;
using RokoRAG.Agent.Credentials;
using RokoRAG.Agent.Transport;
using RokoRAG.Native.V1;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class EncryptionKeyTests
{
    private static EncryptionKeyRequest Key(string id, EncryptionKeyPurpose purpose) => new() { InstallationId = id, Purpose = purpose };
    private static StoreEncryptionKeyRequest Store(EncryptionKeyRequest key, byte[] secret) => new() {
        InstallationId = key.InstallationId, Purpose = key.Purpose, Secret = ByteString.CopyFrom(secret) };

    // Keys are separate and identical retries do not write.
    [Fact]
    public async Task Keys_are_separate_and_identical_retries_do_not_write()
    {
        Broker broker = new();
        EncryptionKeyGrpcService service = new(broker);
        foreach (string id in new[] { Guid.NewGuid().ToString(), Guid.NewGuid().ToString() })
        foreach (var purpose in new[] { EncryptionKeyPurpose.DatabaseTdeKeyring, EncryptionKeyPurpose.BackupRepositoryPassphrase })
        {
            var key = Key(id, purpose);
            Assert.False((await service.Status(key, new Context())).Available);
            var missing = await Assert.ThrowsAsync<RpcException>(() => service.Resolve(key, new Context()));
            Assert.Equal(StatusCode.NotFound, missing.StatusCode);
            byte[] bytes = Enumerable.Repeat((byte)(broker.Writes + 1), 2560).ToArray();
            var request = Store(key, bytes);
            await service.StoreOnce(request, new Context());
            Assert.Empty(request.Secret);
            Assert.All(broker.Submitted.ToArray(), b => Assert.Equal((byte)0, b));
            await service.StoreOnce(Store(key, bytes), new Context());
            Assert.True((await service.Status(key, new Context())).Available);
            Assert.Equal(bytes, (await service.Resolve(key, new Context())).Secret.ToByteArray());
            var conflict = await Assert.ThrowsAsync<RpcException>(() => service.StoreOnce(Store(key, [99]), new Context()));
            Assert.Equal(StatusCode.AlreadyExists, conflict.StatusCode);
        }
        Assert.Equal(4, broker.Writes);
        Assert.All(broker.Values.Keys, key => Assert.Equal(CredentialPurpose.EncryptionKey, key.Purpose));
    }

    // Invalid requests do not write.
    [Theory]
    [InlineData("bad", 1, 1)]
    [InlineData("00000000-0000-0000-0000-000000000000", 1, 1)]
    [InlineData("05231597-cd81-4aae-b0cb-97e19fe7207b", 0, 1)]
    [InlineData("05231597-cd81-4aae-b0cb-97e19fe7207b", 99, 1)]
    [InlineData("05231597-cd81-4aae-b0cb-97e19fe7207b", 1, 0)]
    [InlineData("05231597-cd81-4aae-b0cb-97e19fe7207b", 1, 2561)]
    public async Task Invalid_requests_do_not_write(string id, int purpose, int size)
    {
        Broker broker = new();
        var request = Store(Key(id, (EncryptionKeyPurpose)purpose), new byte[size]);
        var error = await Assert.ThrowsAsync<RpcException>(() => new EncryptionKeyGrpcService(broker).StoreOnce(request, new Context()));
        Assert.Equal(StatusCode.InvalidArgument, error.StatusCode);
        Assert.Empty(request.Secret);
        Assert.Equal(0, broker.Writes);
    }

    // Read failure is unavailable and never writes.
    [Fact]
    public async Task Read_failure_is_unavailable_and_never_writes()
    {
        Broker broker = new() { Fail = true };
        EncryptionKeyGrpcService service = new(broker);
        var key = Key(Guid.NewGuid().ToString(), EncryptionKeyPurpose.DatabaseTdeKeyring);
        foreach (Func<Task> call in new Func<Task>[] {
            async () => { await service.StoreOnce(Store(key, [1]), new Context()); },
            async () => { await service.Status(key, new Context()); },
            async () => { await service.Resolve(key, new Context()); } })
        {
            var error = await Assert.ThrowsAsync<RpcException>(call);
            Assert.Equal(StatusCode.Unavailable, error.StatusCode);
            Assert.DoesNotContain("private", error.ToString());
        }
        Assert.Equal(0, broker.Writes);
    }

    // Only application role is allowed.
    [Theory]
    [InlineData(null, false)]
    [InlineData("controller", false)]
    [InlineData("application", true)]
    public void Only_application_role_is_allowed(string? role, bool allowed)
    {
        var policy = new ApplicationAuthorizationPolicy();
        foreach (string method in new[] { "StoreOnce", "Status", "Resolve" })
            Assert.Equal(allowed, policy.IsAllowed(role, "/rokorag.native.v1.EncryptionKey/" + method));
        Assert.False(policy.IsAllowed(role, "/rokorag.native.v1.EncryptionKey/Delete"));
    }

    private sealed class Broker : IWritableCredentialBroker
    {
        public Dictionary<CredentialRequest, byte[]> Values = new();
        public ReadOnlyMemory<byte> Submitted;
        public int Writes;
        public bool Fail;
        public ValueTask StoreAsync(CredentialRequest request, string username, ReadOnlyMemory<byte> secret, CancellationToken cancellationToken)
        { Submitted = secret; Values[request] = secret.ToArray(); Writes++; return ValueTask.CompletedTask; }
        public ValueTask<ICredentialLease> AcquireAsync(CredentialRequest request, CancellationToken cancellationToken)
        {
            if (Fail) throw new Win32Exception(5, "private");
            if (!Values.TryGetValue(request, out var secret)) throw new CredentialNotFoundException("Missing");
            return ValueTask.FromResult<ICredentialLease>(new Lease(secret.ToArray()));
        }
    }
    private sealed class Lease(byte[] secret) : ICredentialLease
    {
        public string Username => "RokoRAG encryption";
        public ReadOnlyMemory<byte> Secret => secret;
        public string Version => "1";
        public ValueTask DisposeAsync() { Array.Clear(secret); return ValueTask.CompletedTask; }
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
