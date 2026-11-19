// SPDX-License-Identifier: GPL-3.0-only
using System.ComponentModel;
using RokoRAG.Agent.Credentials;

namespace RokoRAG.Agent.Architecture.Tests;

public sealed class CredentialStoreOnceTests
{
    private static readonly CredentialRequest Request = new(Guid.NewGuid(), CredentialPurpose.Storage, "test");

    // Concurrent identical retries store once.
    [Fact]
    public async Task Concurrent_identical_retries_store_once()
    {
        Broker broker = new();
        await Task.WhenAll(Enumerable.Range(0, 10).Select(_ =>
            broker.StoreOnceAsync(Request, "user", new byte[] { 1 }, default).AsTask()));
        Assert.Equal(1, broker.Writes);
        Assert.Equal(9, broker.Disposals);
    }

    // Different credentials are not replaced.
    [Theory]
    [InlineData("user", 2)]
    [InlineData("other", 1)]
    public async Task Different_credentials_are_not_replaced(string username, byte value)
    {
        Broker broker = new();
        await broker.StoreOnceAsync(Request, "user", new byte[] { 1 }, default);
        await Assert.ThrowsAsync<InvalidOperationException>(() =>
            broker.StoreOnceAsync(Request, username, new[] { value }, default).AsTask());
        Assert.Equal(1, broker.Writes);
        Assert.Equal(1, broker.Disposals);
    }

    // Read failures never create credentials.
    [Fact]
    public async Task Read_failures_never_create_credentials()
    {
        foreach (Exception error in new Exception[] { new Win32Exception(5), new CredentialUnavailableException("Unavailable") })
        {
            Broker broker = new() { ReadError = error };
            Assert.Same(error, await Record.ExceptionAsync(() =>
                broker.StoreOnceAsync(Request, "user", new byte[] { 1 }, default).AsTask()));
            Assert.Equal(0, broker.Writes);
        }
    }

    // Cancellation does not write.
    [Fact]
    public async Task Cancellation_does_not_write()
    {
        Broker broker = new();
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() =>
            broker.StoreOnceAsync(Request, "user", new byte[] { 1 }, new CancellationToken(true)).AsTask());
        Assert.Equal(0, broker.Writes);
    }

    private sealed class Broker : IWritableCredentialBroker
    {
        private byte[]? secret;
        private string username = "";
        public Exception? ReadError;
        public int Writes, Disposals;

        public async ValueTask<ICredentialLease> AcquireAsync(CredentialRequest request, CancellationToken cancellationToken)
        {
            await Task.Yield();
            if (ReadError is not null) throw ReadError;
            if (secret is null) throw new CredentialNotFoundException("Missing");
            return new Lease(this, username, secret);
        }

        public ValueTask StoreAsync(CredentialRequest request, string name, ReadOnlyMemory<byte> value, CancellationToken cancellationToken)
        { username = name; secret = value.ToArray(); Writes++; return ValueTask.CompletedTask; }

        private sealed class Lease(Broker broker, string username, byte[] secret) : ICredentialLease
        {
            public string Username => username;
            public ReadOnlyMemory<byte> Secret => secret;
            public string Version => "1";
            public ValueTask DisposeAsync() { broker.Disposals++; return ValueTask.CompletedTask; }
        }
    }
}
