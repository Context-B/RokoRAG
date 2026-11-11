// SPDX-License-Identifier: GPL-3.0-only
using System.Security.Cryptography;

namespace RokoRAG.Agent.Credentials;

public static class CredentialBrokerExtensions
{
    private static readonly SemaphoreSlim Writes = new(1, 1);

    // Serializes StoreOnce calls within this process. StoreAsync still permits replacement;
    // callers must use StoreOnceAsync consistently for credentials that must not change.
    public static async ValueTask StoreOnceAsync(this IWritableCredentialBroker broker,
        CredentialRequest request, string username, ReadOnlyMemory<byte> secret,
        CancellationToken cancellationToken)
    {
        if (secret.IsEmpty) throw new ArgumentException("A secret is required.", nameof(secret));
        await Writes.WaitAsync(cancellationToken);
        try
        {
            ICredentialLease existing;
            try { existing = await broker.AcquireAsync(request, cancellationToken); }
            catch (CredentialNotFoundException)
            {
                await broker.StoreAsync(request, username, secret, cancellationToken);
                return;
            }
            await using (existing)
            {
                if (existing.Username != username.Trim() ||
                    !CryptographicOperations.FixedTimeEquals(existing.Secret.Span, secret.Span))
                    throw new InvalidOperationException("A different credential already exists; it was not replaced.");
            }
        }
        finally { Writes.Release(); }
    }
}
