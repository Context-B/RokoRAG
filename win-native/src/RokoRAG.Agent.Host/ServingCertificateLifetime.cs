using System.Security.Cryptography.X509Certificates;
using RokoRAG.Agent.Management;

namespace RokoRAG.Agent.Host;

/// <summary>New TLS handshakes see renewed certificates without a Native restart.</summary>
public sealed class ServingCertificateLifetime(NativeTrustAuthority trust) : IDisposable
{
    private readonly object gate = new();
    private readonly List<X509Certificate2> certificates = [];
    public X509Certificate2 Current()
    {
        lock (gate)
        {
            if (certificates.Count == 0 || certificates[^1].NotAfter.ToUniversalTime() < DateTime.UtcNow.AddDays(30))
            {
                var candidate = trust.ServingCertificate();
                // A blocked audit channel can defer renewal. Do not retain another
                // copy of the unchanged serving certificate on every TLS handshake.
                if (certificates.Count > 0 && candidate.RawData.AsSpan().SequenceEqual(certificates[^1].RawData))
                    candidate.Dispose();
                else certificates.Add(candidate);
            }
            return certificates[^1];
        }
    }
    public void Dispose() { foreach (var certificate in certificates) certificate.Dispose(); }
}
